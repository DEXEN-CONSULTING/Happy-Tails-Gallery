document.querySelectorAll("[data-search]").forEach((input) => {
  input.addEventListener("input", () => {
    const query = input.value.trim().toLowerCase();
    document.querySelectorAll("[data-name]").forEach((item) => { item.hidden = !item.dataset.name.includes(query); });
    document.querySelectorAll("[data-section]").forEach((section) => { section.hidden = !section.querySelector("[data-name]:not([hidden])"); });
  });
});

document.querySelectorAll("form[data-confirm]").forEach((form) => {
  form.addEventListener("submit", (event) => { if (!confirm(form.dataset.confirm)) event.preventDefault(); });
});

document.querySelectorAll("[data-copy]").forEach((button) => {
  button.addEventListener("click", async () => {
    await navigator.clipboard.writeText(button.dataset.copy);
    const text = button.querySelector("span") || button;
    const label = text.textContent;
    text.textContent = button.dataset.copied || "Link copied";
    setTimeout(() => { text.textContent = label; }, 2000);
  });
});

document.querySelectorAll("form[data-upload]").forEach((form) => {
  const input = form.querySelector("input[type=file]");
  const progress = form.querySelector(".progress");
  if ("open" in form.dataset) form.scrollIntoView({ block: "center" });
  input.addEventListener("change", async () => {
    const files = [...input.files];
    const batch = `${new Date().toLocaleString("sv").slice(0, 16)} ${Math.random().toString(36).slice(2, 6)}`;
    const inbox = form.action.endsWith("/inbox");
    progress.hidden = false;
    let failed = 0, skipped = 0, done = 0;
    const lost = [];
    const warn = (event) => { event.preventDefault(); event.returnValue = ""; };
    const stopped = () => {
      if (!inbox || done >= files.length) return;
      const body = new FormData();
      body.append("batch", batch);
      body.append("done", done);
      body.append("total", files.length);
      navigator.sendBeacon("/inbox/stopped", body);
    };
    window.addEventListener("beforeunload", warn);
    window.addEventListener("pagehide", stopped);
    const lock = await navigator.wakeLock?.request("screen").catch(() => null);
    for (const [index, file] of files.entries()) {
      progress.textContent = `Uploading ${index + 1} of ${files.length}…${skipped ? ` ${skipped} already in the gallery.` : ""} Keep this page open.`;
      if (inbox && crypto.subtle) {
        const check = new FormData();
        check.append("sha256", [...new Uint8Array(await crypto.subtle.digest("SHA-256", await file.arrayBuffer()))].map((byte) => byte.toString(16).padStart(2, "0")).join(""));
        check.append("filename", file.name);
        check.append("batch", batch);
        check.append("index", index + 1);
        check.append("total", files.length);
        const found = await fetch("/inbox/check", { method: "POST", body: check }).then((response) => response.ok ? response.json() : null).catch(() => null);
        if (found?.exists) { skipped += 1; done += 1; continue; }
      }
      const body = new FormData();
      body.append("files", file);
      body.append("batch", batch);
      if (form.querySelector("input[name=old]")?.checked) body.append("old", "1");
      body.append("index", index + 1);
      body.append("total", files.length);
      let response = null;
      for (let attempt = 1; attempt <= 6; attempt += 1) {
        response = await fetch(form.action, { method: "POST", body, headers: { accept: "application/json" } }).catch(() => null);
        if (response && (response.ok || response.status < 500)) break;
        progress.textContent = `Uploading ${index + 1} of ${files.length}… the server is busy, trying again (${attempt} of 5). Keep this page open.`;
        if (attempt < 6) await new Promise((resolve) => setTimeout(resolve, attempt * 4000));
      }
      if (!response || !response.ok) { failed += 1; lost.push(file.name); }
      else if (inbox) skipped += (await response.json().catch(() => ({}))).duplicates || 0;
      done += 1;
    }
    window.removeEventListener("beforeunload", warn);
    window.removeEventListener("pagehide", stopped);
    lock?.release();
    const added = files.length - failed - skipped;
    progress.textContent = `${added} uploaded${skipped ? `, ${skipped} already in the gallery and skipped` : ""}${failed ? `, ${failed} could not be uploaded: ${lost.join(", ")}. Choose them again` : ""}.`;
    if (form.dataset.after) {
      const finish = new FormData();
      finish.append("batch", batch);
      finish.append("sent", files.length - failed);
      finish.append("failed", failed);
      finish.append("lost", lost.join(", "));
      await fetch(form.dataset.after, { method: "POST", body: finish }).catch(() => null);
      if (!failed) setTimeout(() => location.assign("/unnamed"), skipped ? 4000 : 600);
      return;
    }
    setTimeout(() => location.replace(location.pathname), failed ? 2500 : 600);
  });
});

const claudeShare = { key: "", list: [], files: [], busy: false };
const shareWithClaude = async (refs, say) => {
  if (!refs.length || claudeShare.busy) return;
  claudeShare.busy = true;
  const phone = Boolean(navigator.share) && matchMedia("(pointer: coarse)").matches;
  const key = refs.join(" ");
  if (claudeShare.key !== key) {
    say(refs.length === 1 ? "Getting the photo ready…" : `Getting ${refs.length} photos ready…`);
    const response = await fetch(`/claude/photos?${new URLSearchParams(refs.map((ref) => ["refs", ref]))}`).catch(() => null);
    const list = response && response.ok ? await response.json().catch(() => []) : [];
    if (!list.length) { say("That didn't load. Please try again."); claudeShare.busy = false; return; }
    const pictures = phone && list.length <= 10 ? await Promise.all(list.map(async (photo) => {
      const picture = await fetch(`/claude/photos/${photo.ref}.jpg`).catch(() => null);
      return picture && picture.ok ? new File([await picture.blob()], `${photo.ref}.jpg`, { type: "image/jpeg" }) : null;
    })) : [];
    Object.assign(claudeShare, { key, list, files: pictures.filter(Boolean) });
  }
  const { list, files } = claudeShare;
  const text = [`Happy Tails photo${list.length === 1 ? "" : "s"}:`, ...list.map((photo) => `${photo.ref} ${photo.dogs}`.trim())].join("\n");
  try {
    if (phone) await navigator.share(files.length === list.length && navigator.canShare?.({ files, text }) ? { files, text } : { text });
    else await navigator.clipboard.writeText(text);
    say(phone ? "" : "Copied. Paste it in Claude.");
  } catch (error) {
    say(error.name === "AbortError" ? "" : phone ? "Ready. Tap again to send." : "Ready. Click again to copy.");
  }
  claudeShare.busy = false;
};

document.querySelectorAll("dialog.viewer").forEach((viewer) => {
  const photos = [...document.querySelectorAll("[data-full]")];
  const image = viewer.querySelector("img");
  const download = viewer.querySelector("[data-download-link]");
  const age = viewer.querySelector("[data-age-label]");
  const cover = viewer.querySelector("[data-cover-form]");
  const remove = viewer.querySelector("[data-delete-form]");
  const reassign = viewer.querySelector("[data-reassign-form]");
  const skip = viewer.querySelector("[data-skip-form]");
  const notMe = viewer.querySelector("[data-not-me-form]");
  const archive = viewer.querySelector("[data-archive-form]");
  const note = viewer.querySelector("[data-collect-note]");
  const collect = document.querySelector("[data-collect]");
  const menu = viewer.querySelector("[data-viewer-menu]");
  const toggle = viewer.querySelector("[data-viewer-menu-toggle]");
  const panel = viewer.querySelector("[data-viewer-menu-panel]");
  const flags = [...viewer.querySelectorAll("[data-flag]")];
  const referenceToggle = viewer.querySelector("[data-reference-toggle]");
  const likesLine = viewer.querySelector("[data-likes-line]");
  const mark = (button, on) => { button.querySelector("[data-label]").textContent = on ? button.dataset.on : button.dataset.off; button.setAttribute("aria-pressed", String(Boolean(on))); };
  const warm = new Map();
  const strip = document.createElement("div");
  strip.className = "viewer-strip";
  strip.setAttribute("aria-label", "All photos");
  const frames = photos.map((button, index) => {
    const frame = document.createElement("button");
    frame.type = "button";
    frame.className = "viewer-frame";
    frame.setAttribute("aria-label", `Photo ${index + 1}`);
    const thumb = document.createElement("img");
    thumb.loading = "lazy";
    thumb.alt = "";
    thumb.src = button.querySelector("img")?.currentSrc || button.dataset.preview || button.dataset.full;
    frame.append(thumb);
    frame.addEventListener("click", () => show(index));
    return frame;
  });
  strip.append(...frames);
  if (photos.length > 1) viewer.querySelector(".viewer-bar").before(strip);
  let current = 0;
  let sharpen = null;
  const setMenu = (open) => {
    if (!menu) return;
    panel.hidden = !open;
    toggle.setAttribute("aria-expanded", String(open));
  };
  const show = (index) => {
    current = (index + photos.length) % photos.length;
    const photo = photos[current].dataset;
    const wanted = current;
    clearTimeout(sharpen);
    image.src = warm.has(photo.full) ? photo.full : photo.preview || photo.full;
    if (image.src !== photo.full && photo.preview) {
      sharpen = setTimeout(() => {
        const full = new Image();
        full.onload = () => { warm.set(photo.full, true); if (current === wanted) image.src = photo.full; };
        full.src = photo.full;
      }, 250);
    }
    [1, -1, 2, -2, 3, -3].forEach((step) => {
      const near = photos.at((current + step) % photos.length).dataset;
      const url = near.preview || near.full;
      if (!warm.has(url)) { const ahead = new Image(); ahead.src = url; warm.set(url, false); }
    });
    setMenu(false);
    frames.forEach((frame, index) => frame.classList.toggle("is-current", index === current));
    if (viewer.open) frames[current]?.scrollIntoView({ block: "nearest", inline: "center", behavior: "smooth" });
    else requestAnimationFrame(() => frames[current]?.scrollIntoView({ block: "nearest", inline: "center" }));
    download.href = photo.download;
    if (age) age.textContent = photo.age || "";
    flags.forEach((button) => { mark(button, photo[button.dataset.flag]); if (button.dataset.flag === "background") button.hidden = photo.ref?.startsWith("photo:"); });
    if (likesLine) { likesLine.textContent = photo.likes ? `Liked by ${photo.likes}` : ""; likesLine.hidden = !photo.likes; }
    if (referenceToggle) mark(referenceToggle, photo.reference);
    if (cover) cover.action = `/photos/${photo.id}/cover`;
    if (remove) remove.action = `/photos/${photo.id}/delete`;
    if (reassign) reassign.action = `/photos/${photo.id}/reassign`;
    if (notMe) notMe.action = `/me/photos/${photo.id}/not-me`;
    if (archive) archive.action = `/photos/${photo.id}/archive`;
    if (skip) { skip.action = `/photos/${photo.id}/skip`; skip.closest("details").open = false; }
    if (note) note.hidden = true;
  };
  photos.forEach((button, index) => button.addEventListener("click", () => {
    show(index);
    document.documentElement.classList.add("viewer-open");
    viewer.showModal();
  }));
  viewer.addEventListener("close", () => { document.documentElement.classList.remove("viewer-open"); setMenu(false); });
  viewer.addEventListener("touchmove", (event) => { if (event.touches.length === 1 && !event.target.closest(".dog-picker-panel, .viewer-strip, .sheet")) event.preventDefault(); }, { passive: false });
  toggle?.addEventListener("click", () => setMenu(panel.hidden));
  referenceToggle?.addEventListener("click", async () => {
    const source = photos[current];
    const on = !source.dataset.reference;
    mark(referenceToggle, on);
    if (note) { note.hidden = false; note.textContent = on ? "This is now a reference photo." : "This is no longer a reference photo."; }
    const saved = await setReference(source, on);
    if (!saved) {
      mark(referenceToggle, !on);
      if (note) note.textContent = "That didn't save. Please try again.";
    }
  });
  const showLikes = (source) => { if (!likesLine || source !== photos[current]) return; likesLine.textContent = source.dataset.likes ? `Liked by ${source.dataset.likes}` : ""; likesLine.hidden = !source.dataset.likes; };
  const setFlag = (source, button, name, value, likes) => {
    source.dataset[name] = value;
    source.querySelector(`.flag-${name}`)?.toggleAttribute("hidden", !value);
    if (likes !== undefined) { source.dataset.likes = likes; showLikes(source); }
    if (source === photos[current]) mark(button, value);
  };
  flags.forEach((button) => button.addEventListener("click", async () => {
    const source = photos[current];
    const name = button.dataset.flag;
    const value = source.dataset[name] ? "" : "1";
    const before = { value: source.dataset[name] || "", likes: source.dataset.likes || "" };
    const me = likesLine?.dataset.me || "";
    const names = before.likes ? before.likes.split(", ").filter((person) => person !== me) : [];
    setFlag(source, button, name, value, name === "liked" ? (value && me ? [...names, me] : names).join(", ") : undefined);
    button.classList.remove("is-popping");
    void button.offsetWidth;
    if (value) button.classList.add("is-popping");
    const body = new FormData();
    body.append("ref", source.dataset.ref);
    body.append("name", name);
    body.append("value", value);
    const response = await fetch("/flags", { method: "POST", body }).catch(() => null);
    if (!response || !response.ok) { setFlag(source, button, name, before.value, name === "liked" ? before.likes : undefined); return; }
    const result = await response.json().catch(() => ({}));
    if (result.likes) { source.dataset.likes = result.likes.join(", "); showLikes(source); }
    if (name === "background") {
      if (source.closest("[data-backgrounds]")) source.closest("li").hidden = !value;
      if (note && source === photos[current]) { note.hidden = false; note.textContent = value ? "Added to Backgrounds." : "Taken out of Backgrounds. The photo stays in the gallery."; }
    }
  }));
  viewer.querySelector("[data-claude-share]")?.addEventListener("click", () => {
    const source = photos[current];
    shareWithClaude([source.dataset.ref], (words) => { if (source === photos[current]) { note.textContent = words; note.hidden = !words; } });
  });
  viewer.querySelector("[data-prev]").addEventListener("click", () => show(current - 1));
  viewer.querySelector("[data-next]").addEventListener("click", () => show(current + 1));
  viewer.querySelector("[data-close]").addEventListener("click", () => viewer.close());
  if (collect) {
    const form = collect.querySelector("[data-collect-form]");
    const albums = form.querySelector("[data-collect-album]");
    const fresh = form.querySelector("[data-collect-new]");
    const name = fresh.querySelector("input");
    const refresh = () => { fresh.hidden = albums.value !== "new"; name.required = albums.value === "new"; };
    let last = "";
    albums.addEventListener("change", refresh);
    viewer.querySelector("[data-collect-open]").addEventListener("click", async () => {
      form.elements.ref.value = photos[current].dataset.ref;
      const response = await fetch("/albums/choices").catch(() => null);
      const list = response && response.ok ? await response.json() : [];
      albums.replaceChildren(...list.map((album) => new Option(album.name, album.id)), new Option("A new album", "new"));
      albums.value = list.some((album) => String(album.id) === last) ? last : list.length ? String(list[0].id) : "new";
      name.value = "";
      refresh();
      collect.showModal();
    });
    collect.querySelector("[data-collect-cancel]").addEventListener("click", () => collect.close());
    form.addEventListener("submit", async (event) => {
      event.preventDefault();
      if (form.dataset.bulk === "1") return;
      const body = new FormData(form);
      if (albums.value === "new") body.set("album_id", "");
      const response = await fetch(form.action, { method: "POST", body }).catch(() => null);
      collect.close();
      note.hidden = false;
      if (!response || !response.ok) { note.textContent = "The photo could not be added. Try again."; return; }
      const album = await response.json();
      const link = document.createElement("a");
      link.href = `/albums/${album.id}`;
      link.textContent = album.name;
      note.replaceChildren(album.added ? "Added to " : "Already in ", link);
      last = String(album.id);
    });
  }
  document.addEventListener("keydown", (event) => {
    if (!viewer.open) return;
    if (event.key === "ArrowLeft") show(current - 1);
    if (event.key === "ArrowRight") show(current + 1);
  });
  let startX = null;
  viewer.addEventListener("touchstart", (event) => { startX = event.touches[0].clientX; }, { passive: true });
  viewer.addEventListener("touchend", (event) => {
    if (event.target.closest("[data-viewer-menu], .dog-picker-panel, .viewer-strip")) return;
    const distance = event.changedTouches[0].clientX - startX;
    if (Math.abs(distance) > 50) show(current + (distance < 0 ? 1 : -1));
  });
});

const moveBar = document.querySelector("#move-many");
if (moveBar) {
  const picks = [...document.querySelectorAll("[data-pick]")];
  const count = moveBar.querySelector("[data-pick-count]");
  const target = moveBar.querySelector("select");
  const refresh = () => {
    const chosen = picks.filter((pick) => pick.checked);
    moveBar.hidden = chosen.length === 0;
    const sources = [...new Set(chosen.map((pick) => pick.dataset.from))];
    const who = chosen.length === 1 ? chosen[0].dataset.name : `${chosen.length} dogs`;
    const from = sources.length === 1 ? sources[0] || "No section" : `${sources.length} sections`;
    count.textContent = `Move ${who} from ${from} to`;
    [...target.options].forEach((option) => {
      if (option.hidden) return;
      option.disabled = sources.length === 1 && option.value === sources[0];
      if (option.disabled && option.selected) target.selectedIndex = 0;
    });
  };
  picks.forEach((pick) => pick.addEventListener("change", refresh));
  moveBar.querySelector("[data-pick-clear]").addEventListener("click", () => {
    picks.forEach((pick) => { pick.checked = false; });
    target.selectedIndex = 0;
    refresh();
  });
  document.querySelectorAll(".move-dog").forEach((dog) => {
    dog.addEventListener("dragstart", (event) => { event.dataTransfer.setData("text/plain", dog.dataset.dogId); });
  });
  document.querySelectorAll(".drop-zone").forEach((zone) => {
    zone.addEventListener("dragover", (event) => { event.preventDefault(); zone.classList.add("drop-over"); });
    zone.addEventListener("dragleave", () => zone.classList.remove("drop-over"));
    zone.addEventListener("drop", async (event) => {
      event.preventDefault();
      zone.classList.remove("drop-over");
      const body = new FormData();
      body.append("dog_ids", event.dataTransfer.getData("text/plain"));
      body.append("section", zone.dataset.sectionName);
      await fetch("/dogs/move", { method: "POST", body });
      location.reload();
    });
  });
}

document.querySelectorAll("[data-autosubmit-reassign]").forEach((select) => {
  select.addEventListener("change", () => select.form.submit());
});

document.querySelectorAll("[data-new-toggle]").forEach((select) => {
  const fields = select.form.querySelector("[data-new-fields]");
  const name = fields.querySelector("input");
  const refresh = () => { fields.hidden = select.value !== ""; name.required = select.value === ""; };
  select.addEventListener("change", refresh);
  refresh();
});

document.querySelectorAll("[data-pin-form]").forEach((form) => {
  const input = form.querySelector("input[name=pin]");
  form.querySelectorAll("[data-pin-key]").forEach((key) => key.addEventListener("click", () => {
    if (input.value.length < 4) input.value += key.dataset.pinKey;
    if (input.value.length === 4) form.requestSubmit();
  }));
  form.querySelector("[data-pin-del]").addEventListener("click", () => { input.value = input.value.slice(0, -1); });
  input.addEventListener("input", () => { if (/^\d{4}$/.test(input.value)) form.requestSubmit(); });
});

document.querySelectorAll("select[data-dog-picker]").forEach((select) => {
  const picker = document.createElement("div");
  const button = document.createElement("button");
  const panel = document.createElement("div");
  const list = document.createElement("ul");
  const search = document.createElement("input");
  const choices = [...select.options].filter((option) => !option.hidden);
  const face = (option) => {
    const box = document.createElement("span");
    box.className = "dog-picker-face";
    if (option.dataset.thumb) box.innerHTML = `<img src="${option.dataset.thumb}" alt="" loading="lazy">`;
    else box.innerHTML = /^\d+$/.test(option.value) ? '<svg aria-hidden="true"><use href="#i-paw"/></svg>' : '<svg class="dog-picker-plain" aria-hidden="true"><use href="#i-plus"/></svg>';
    return box;
  };
  const row = (option) => {
    const item = document.createElement("li");
    const name = document.createElement("span");
    name.textContent = option.textContent;
    item.append(face(option), name);
    return item;
  };
  const render = () => {
    const option = select.options[select.selectedIndex];
    button.replaceChildren(option && !option.hidden ? row(option).firstChild : face({ dataset: {}, value: "0" }), Object.assign(document.createElement("span"), { textContent: option ? option.textContent : "" }));
    items.forEach((item) => item.setAttribute("aria-selected", String(item.dataset.value === select.value && !select.options[select.selectedIndex].hidden)));
  };
  const visible = () => items.filter((item) => !item.hidden);
  const close = (focus) => {
    panel.hidden = true;
    button.setAttribute("aria-expanded", "false");
    if (focus) button.focus();
  };
  const choose = (item) => {
    select.value = item.dataset.value;
    render();
    close(true);
    select.dispatchEvent(new Event("change", { bubbles: true }));
  };
  const open = () => {
    search.value = "";
    items.forEach((item) => { item.hidden = false; });
    panel.hidden = false;
    button.setAttribute("aria-expanded", "true");
    panel.classList.remove("up");
    panel.style.left = "";
    const room = button.getBoundingClientRect();
    if (innerHeight - room.bottom < panel.offsetHeight + 12 && room.top > innerHeight - room.bottom) panel.classList.add("up");
    const edge = panel.getBoundingClientRect();
    if (edge.right > innerWidth - 8) panel.style.left = `${innerWidth - 8 - edge.right}px`;
    (choices.length > 8 ? search : items.find((item) => item.getAttribute("aria-selected") === "true") || visible()[0])?.focus();
  };
  picker.className = "dog-picker";
  button.type = "button";
  button.className = "dog-picker-button";
  button.setAttribute("aria-haspopup", "listbox");
  button.setAttribute("aria-expanded", "false");
  button.setAttribute("aria-label", (select.labels[0]?.textContent.trim() || "Choose a dog").replace(/\s+/g, " "));
  panel.className = "dog-picker-panel";
  panel.hidden = true;
  list.setAttribute("role", "listbox");
  search.type = "search";
  search.placeholder = "Find a dog";
  search.autocomplete = "off";
  search.setAttribute("aria-label", "Find a dog");
  const items = choices.map((option) => {
    const item = row(option);
    item.dataset.value = option.value;
    item.dataset.name = option.textContent.toLowerCase();
    item.setAttribute("role", "option");
    item.tabIndex = -1;
    item.addEventListener("click", () => choose(item));
    return item;
  });
  list.append(...items);
  if (choices.length > 8) panel.append(search);
  panel.append(list);
  picker.append(button, panel);
  select.before(picker);
  select.hidden = true;
  if (select.required) {
    select.required = false;
    select.form.addEventListener("submit", (event) => { if (!select.value) { event.preventDefault(); open(); } });
  }
  render();
  select.addEventListener("refresh", () => { search.value = ""; items.forEach((item) => { item.hidden = false; }); render(); });
  select.addEventListener("open", open);
  button.addEventListener("click", () => (panel.hidden ? open() : close(true)));
  search.addEventListener("input", () => {
    const query = search.value.trim().toLowerCase();
    items.forEach((item) => { item.hidden = !item.dataset.name.includes(query); });
  });
  panel.addEventListener("keydown", (event) => {
    event.stopPropagation();
    const shown = visible();
    const index = shown.indexOf(document.activeElement);
    if (event.key === "ArrowDown") { event.preventDefault(); shown[Math.min(index + 1, shown.length - 1)]?.focus(); }
    if (event.key === "ArrowUp") { event.preventDefault(); (index <= 0 && choices.length > 8 ? search : shown[Math.max(index - 1, 0)])?.focus(); }
    if ((event.key === "Enter" || event.key === " ") && index >= 0) { event.preventDefault(); choose(shown[index]); }
    if (event.key === "Enter" && document.activeElement === search && shown.length) { event.preventDefault(); choose(shown[0]); }
    if (event.key === "Escape") { event.preventDefault(); close(true); }
    if (event.key === "Tab") close(false);
  });
  ["touchstart", "touchend"].forEach((type) => panel.addEventListener(type, (event) => event.stopPropagation(), { passive: true }));
  document.addEventListener("click", (event) => { if (!picker.contains(event.target)) close(false); });
});

document.querySelectorAll("[data-cleanup-pick]").forEach((form) => {
  const limit = Number(form.dataset.limit);
  const boxes = [...form.querySelectorAll("input[type=checkbox]")];
  const count = form.querySelector("[data-pick-count]");
  const submit = form.querySelector("button[type=submit]");
  const refresh = () => {
    const picked = boxes.filter((box) => box.checked).length;
    boxes.forEach((box) => { box.disabled = !box.checked && picked >= limit; });
    count.textContent = picked < 2 ? `Choose ${2 - picked} more` : "Ready";
    submit.disabled = picked < 2;
  };
  boxes.forEach((box) => box.addEventListener("change", refresh));
  refresh();
});

document.querySelectorAll("[data-cleanup-form]").forEach((form) => {
  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    const item = form.closest("[data-cleanup-item]");
    const button = event.submitter || form.querySelector("button");
    item.querySelectorAll("button").forEach((each) => { each.disabled = true; });
    const response = await fetch(form.action, { method: "POST", body: new FormData(form) });
    if (!response.ok) {
      item.querySelectorAll("button").forEach((each) => { each.disabled = false; });
      return;
    }
    const done = item.querySelector("[data-cleanup-done]");
    done.textContent = button.dataset.done;
    done.hidden = false;
    item.querySelector(".cleanup-actions").hidden = true;
    item.classList.add("cleaned");
  });
});

document.querySelectorAll("select[data-autosubmit]").forEach((select) => {
  select.addEventListener("change", () => select.form.submit());
});

document.querySelectorAll("form[data-pick-photos]").forEach((form) => {
  const submit = form.querySelector("[data-pick-submit]");
  const refresh = () => {
    const picked = form.querySelectorAll("input[type=checkbox]:checked:not(:disabled)").length;
    submit.disabled = !picked;
    submit.textContent = picked ? `Add ${picked} photo${picked === 1 ? "" : "s"}` : "Add photos";
  };
  form.addEventListener("change", refresh);
  refresh();
});

const askDog = (root, card, skip) => new Promise((resolve) => {
  const dialog = root.querySelector("[data-pick-dog]");
  if (!dialog) {
    resolve({ unsure: true });
    return;
  }
  const select = dialog.querySelector("[data-pick-select]");
  dialog.querySelector("[data-pick-new]").href = card.dataset.face ? `/dogs/new?face=${card.dataset.face}` : `/dogs/new?photo=${card.dataset.photo}`;
  select.selectedIndex = 0;
  select.dispatchEvent(new Event("refresh"));
  let answered = false;
  const done = (answer) => {
    if (answered) return;
    answered = true;
    select.removeEventListener("change", picked);
    if (dialog.open) dialog.close();
    resolve(answer);
  };
  const picked = () => { if (select.value) done({ dog: select.value }); };
  select.addEventListener("change", picked);
  const top = dialog.querySelector("[data-pick-top]");
  const topNote = dialog.querySelector("[data-pick-top-note]");
  top.replaceChildren();
  topNote.hidden = true;
  if (card.dataset.face) {
    const query = new URLSearchParams(skip.filter(Boolean).map((id) => ["skip", id]));
    fetch(`/faces/${card.dataset.face}/top?${query}`).then((response) => (response.ok ? response.json() : { dogs: [] })).then(({ dogs }) => {
      if (answered) return;
      topNote.hidden = !dogs.length;
      top.replaceChildren(...dogs.map((dog) => {
        const button = document.createElement("button");
        button.type = "button";
        button.className = "pick-top-dog";
        const face = document.createElement("img");
        face.src = dog.thumb || document.querySelector("link[rel=icon]")?.href || "";
        face.alt = "";
        const name = document.createElement("span");
        name.textContent = dog.name;
        button.append(face, name);
        button.addEventListener("click", () => done({ dog: String(dog.id) }));
        return button;
      }));
    }).catch(() => {});
  }
  const unsure = dialog.querySelector('[data-pick="unsure"]');
  if (unsure) unsure.onclick = () => done({ unsure: true });
  dialog.querySelector('[data-pick="skip"]').onclick = () => done({ skip: true });
  dialog.querySelector('[data-pick="delete"]').onclick = () => done({ remove: true });
  dialog.querySelector('[data-pick="cancel"]').onclick = () => done({ cancel: true });
  dialog.addEventListener("close", () => done({ cancel: true }), { once: true });
  dialog.showModal();
  select.dispatchEvent(new Event("open"));
});

const swipeable = (root, send, undone) => {
  const deck = root.querySelector("[data-deck]");
  const top = () => deck.querySelector(".swipe-card:not(.is-gone)");
  const down = Boolean(root.querySelector('[data-choice="down"]'));
  const undo = root.querySelector("[data-undo]");
  const history = [];
  let busy = false;
  const showUndo = () => { if (undo) undo.hidden = !history.length; };
  const go = async (card, direction) => {
    if (busy || !card) return;
    busy = true;
    card.classList.add("is-gone", `to-${direction}`);
    const keep = await send(card, direction).catch(() => "failed");
    busy = false;
    if (keep === true || keep === "failed") {
      card.classList.remove("is-gone", `to-${direction}`);
      card.style.transform = "";
      return;
    }
    if (keep?.undo) {
      history.push({ card, direction, ...keep });
      history.splice(0, history.length - 3);
    }
    showUndo();
    setTimeout(() => card.remove(), 400);
  };
  const back = async () => {
    if (busy || !history.length) return;
    busy = true;
    const step = history.pop();
    const body = new FormData();
    body.append("token", step.undo);
    const response = await fetch("/undo", { method: "POST", body }).catch(() => null);
    busy = false;
    showUndo();
    if (!response || !response.ok) return;
    step.card.classList.remove("is-gone", `to-${step.direction}`);
    step.card.style.transform = "";
    deck.prepend(step.card);
    undone?.(step);
  };
  undo?.addEventListener("click", back);
  showUndo();
  let start = null;
  deck.addEventListener("pointerdown", (event) => {
    const card = top();
    if (!card || !card.contains(event.target)) return;
    start = { x: event.clientX, y: event.clientY, card };
    card.setPointerCapture(event.pointerId);
    card.classList.add("is-dragging");
  });
  deck.addEventListener("pointermove", (event) => {
    if (!start) return;
    const dx = event.clientX - start.x;
    const dy = event.clientY - start.y;
    start.card.style.transform = `translate(${dx}px, ${down ? dy : Math.min(dy, 40)}px) rotate(${dx / 18}deg)`;
    start.card.dataset.lean = dy < -60 && Math.abs(dy) > Math.abs(dx) ? "up" : down && dy > 60 && Math.abs(dy) > Math.abs(dx) ? "down" : dx > 40 ? "right" : dx < -40 ? "left" : "";
  });
  const release = (event) => {
    if (!start) return;
    const { card } = start;
    const dx = event.clientX - start.x;
    const dy = event.clientY - start.y;
    start = null;
    card.classList.remove("is-dragging");
    card.dataset.lean = "";
    if (dy < -90 && Math.abs(dy) > Math.abs(dx)) go(card, "up");
    else if (down && dy > 90 && Math.abs(dy) > Math.abs(dx)) go(card, "down");
    else if (Math.abs(dx) > 90) go(card, dx > 0 ? "right" : "left");
    else card.style.transform = "";
  };
  deck.addEventListener("pointerup", release);
  deck.addEventListener("pointercancel", release);
  root.querySelectorAll("[data-choice]").forEach((button) => button.addEventListener("click", () => go(top(), button.dataset.choice)));
  document.addEventListener("keydown", (event) => {
    if (event.target.closest?.("input, textarea, select, dialog[open]")) return;
    if (event.key === "Backspace" || (event.key === "z" && (event.ctrlKey || event.metaKey))) {
      event.preventDefault();
      back();
      return;
    }
    const direction = { ArrowLeft: "left", ArrowRight: "right", ArrowUp: "up", ...(down ? { ArrowDown: "down" } : {}) }[event.key];
    if (!direction) return;
    event.preventDefault();
    go(top(), direction);
  });
  return top;
};

document.querySelectorAll("[data-swipe]").forEach((swipe) => {
  const empty = swipe.querySelector("[data-empty]");
  const progress = swipe.querySelector("[data-progress]");
  const finish = swipe.querySelector("[data-finish]");
  const ids = { left: swipe.dataset.left, right: swipe.dataset.right };
  const counts = { [ids.left]: 0, [ids.right]: 0 };
  let left = Number(swipe.dataset.total);
  const refresh = () => {
    progress.textContent = left ? `${left} photo${left === 1 ? "" : "s"} to go` : "All done";
    swipe.querySelectorAll("[data-count]").forEach((count) => { count.textContent = counts[count.dataset.count]; });
    finish.disabled = swipe.dataset.ready !== "1" && (!counts[ids.left] || !counts[ids.right]);
    empty.hidden = Boolean(top());
  };
  const top = swipeable(swipe, async (card, direction) => {
    let choice = direction === "down" ? "both" : direction === "delete" ? "delete" : ids[direction];
    if (direction === "up") {
      const answer = await askDog(swipe, card, [ids.left, ids.right]);
      if (answer.cancel) return true;
      choice = answer.skip ? "skip" : answer.remove ? "delete" : answer.dog || "neither";
    }
    const body = new FormData();
    body.append("photo_id", card.dataset.photo);
    body.append("choice", choice);
    body.append("dogs", ids.left);
    body.append("dogs", ids.right);
    const response = await fetch("/cleanup/swipe", { method: "POST", body }).catch(() => null);
    if (!response || !response.ok) {
      progress.textContent = response?.status === 409 ? "This photo has a Like or is public, so it stays." : "That one didn't save. Please try again.";
      return true;
    }
    const result = await response.json().catch(() => ({}));
    if (choice in counts) counts[choice] += 1;
    if (direction === "down") { counts[ids.left] += 1; counts[ids.right] += 1; }
    left -= 1;
    setTimeout(refresh, 0);
    return { undo: result.undo, choice };
  }, (step) => {
    if (step.choice in counts) counts[step.choice] -= 1;
    if (step.direction === "down") { counts[ids.left] -= 1; counts[ids.right] -= 1; }
    left += 1;
    refresh();
  });
  refresh();
});

document.querySelectorAll("[data-sort]").forEach((sort) => {
  const empty = sort.querySelector("[data-empty]");
  const progress = sort.querySelector("[data-progress]");
  const names = { left: sort.querySelector("[data-name-left]"), right: sort.querySelector("[data-name-right]") };
  const faces = { left: sort.querySelector("[data-face-left]"), right: sort.querySelector("[data-face-right]") };
  const buttons = { left: sort.querySelector('[data-choice="left"]'), right: sort.querySelector('[data-choice="right"]') };
  let done = 0;
  const show = () => {
    const card = top();
    empty.hidden = Boolean(card);
    progress.textContent = done ? `${done} sorted` : "";
    if (!card) return;
    ["left", "right"].forEach((side) => {
      names[side].textContent = card.dataset[`${side}Name`];
      faces[side].src = card.dataset[`${side}Thumb`] || faces[side].dataset.blank;
      buttons[side].querySelector("span").textContent = card.dataset[`${side}Name`];
      card.querySelector(`.swipe-tag-${side}`).textContent = card.dataset[`${side}Name`];
    });
  };
  const top = swipeable(sort, async (card, direction) => {
    let choice = direction === "delete" ? "delete" : card.dataset[`${direction}Id`];
    if (direction === "up") {
      const answer = await askDog(sort, card, [card.dataset.leftId, card.dataset.rightId]);
      if (answer.cancel) return true;
      choice = answer.skip ? "skip" : answer.remove ? "delete" : answer.dog || "neither";
    }
    const body = new FormData();
    body.append("choice", choice);
    const response = await fetch(`/sort/${card.dataset.face}`, { method: "POST", body }).catch(() => null);
    if (!response || !response.ok) {
      progress.textContent = response?.status === 409 ? "This photo has a Like or is public, so it stays." : "That one didn't save. Please try again.";
      return true;
    }
    const result = await response.json();
    if (result.next) {
      Object.assign(card.dataset, { leftId: result.next.left.id, leftName: result.next.left.name, leftThumb: result.next.left.thumb, rightId: result.next.right.id, rightName: result.next.right.name, rightThumb: result.next.right.thumb });
      progress.textContent = "Here are the next two it could be.";
      setTimeout(show, 450);
      return true;
    }
    done += 1;
    setTimeout(show, 0);
    return { undo: result.undo };
  }, () => {
    done -= 1;
    show();
  });
  show();
});

document.querySelectorAll("[data-menu]").forEach((menu) => {
  document.addEventListener("click", (event) => { if (menu.open && !menu.contains(event.target)) menu.open = false; });
  document.addEventListener("keydown", (event) => { if (event.key === "Escape" && menu.open) { menu.open = false; menu.querySelector("summary").focus(); } });
});

document.querySelectorAll("[data-countdown]").forEach((countdown) => {
  const key = `ht-${countdown.dataset.countdown}`;
  let opened = [];
  try { opened = JSON.parse(localStorage.getItem(key) || "[]"); } catch (error) { opened = []; }
  const save = () => { try { localStorage.setItem(key, JSON.stringify(opened)); } catch (error) { return; } };
  countdown.querySelectorAll(".door-tile").forEach((tile) => {
    if (opened.includes(tile.dataset.day) && !tile.classList.contains("locked")) tile.classList.add("open");
    tile.querySelector(".door-front").addEventListener("click", () => {
      if (tile.classList.contains("locked")) {
        const tag = tile.querySelector("[data-tag]");
        const was = tag.textContent;
        tile.classList.remove("shake");
        void tile.offsetWidth;
        tile.classList.add("shake");
        tag.textContent = "Not yet, no peeking!";
        setTimeout(() => { tag.textContent = was; }, 1400);
        return;
      }
      tile.classList.add("open");
      if (!opened.includes(tile.dataset.day)) opened.push(tile.dataset.day);
      save();
    });
  });
  countdown.querySelector("[data-countdown-reset]").addEventListener("click", () => {
    opened = [];
    save();
    countdown.querySelectorAll(".door-tile.open").forEach((tile) => tile.classList.remove("open"));
  });
});

document.querySelectorAll("[data-share-photos]").forEach((box) => {
  const urls = box.dataset.files.split(" ").filter(Boolean);
  const start = box.querySelector("[data-share-start]");
  const batches = box.querySelector("[data-share-batches]");
  const note = box.querySelector("[data-share-note]");
  const size = 10;
  const probe = new File([new Blob(["x"], { type: "image/jpeg" })], "probe.jpg", { type: "image/jpeg" });
  if (!navigator.canShare || !navigator.canShare({ files: [probe] })) {
    start.hidden = true;
    note.textContent = "This browser can't attach photos to WhatsApp. Download them, then send them from WhatsApp, or open this page on your phone.";
    return;
  }
  start.addEventListener("click", async () => {
    start.disabled = true;
    const files = [];
    for (const [index, url] of urls.entries()) {
      note.textContent = `Getting photo ${index + 1} of ${urls.length} ready…`;
      const response = await fetch(url).catch(() => null);
      if (!response || !response.ok) {
        note.textContent = "A photo didn't load. Please try again.";
        start.disabled = false;
        return;
      }
      files.push(new File([await response.blob()], `${box.dataset.name.replace(/[^A-Za-z0-9]+/g, "-")}-${String(index + 1).padStart(2, "0")}.jpg`, { type: "image/jpeg" }));
    }
    start.hidden = true;
    note.textContent = files.length > size ? "Tap each group in turn, then pick WhatsApp and the chat." : "Tap Send, then pick WhatsApp and the chat.";
    for (let first = 0; first < files.length; first += size) {
      const group = files.slice(first, first + size);
      const button = document.createElement("button");
      button.type = "button";
      button.className = "button primary";
      button.textContent = files.length > size ? `Send photos ${first + 1} to ${first + group.length}` : `Send ${group.length} photo${group.length === 1 ? "" : "s"}`;
      button.addEventListener("click", async () => {
        try {
          await navigator.share({ files: group, title: box.dataset.name });
          button.classList.remove("primary");
          button.textContent = `${button.textContent} · shared`;
        } catch (error) {
          if (error.name !== "AbortError") note.textContent = "The share menu didn't open. Try a smaller group, or download the photos.";
        }
      });
      batches.append(button);
    }
    batches.hidden = false;
  });
});

document.querySelectorAll("[data-notices]").forEach(async (box) => {
  const count = box.querySelector("[data-notice-count]");
  const list = box.querySelector("[data-notice-list]");
  const response = await fetch("/notices").catch(() => null);
  if (!response || !response.ok) return;
  const { items } = await response.json();
  if (!items.length) return;
  count.textContent = items.length;
  count.hidden = false;
  box.classList.add("has-notices");
  list.replaceChildren(...items.map((item) => {
    const link = document.createElement("a");
    link.href = item.href;
    const title = document.createElement("strong");
    title.textContent = item.title;
    const text = document.createElement("small");
    text.textContent = item.text;
    link.append(title, text);
    return link;
  }));
  document.addEventListener("click", (event) => { if (box.open && !box.contains(event.target)) box.open = false; });
});

document.querySelectorAll("[data-select-bar]").forEach((bar) => {
  const photos = [...document.querySelectorAll(".photo[data-ref]")];
  const count = bar.querySelector("[data-select-count]");
  const menuButton = bar.querySelector("[data-select-menu]");
  const panel = bar.querySelector("[data-select-panel]");
  const toast = document.querySelector("[data-select-toast]");
  const message = toast.querySelector("[data-select-message]");
  const days = [...document.querySelectorAll("[data-select-day]")];
  const collect = document.querySelector("[data-collect]");
  const chosen = new Set();
  let selecting = false;
  let pressed = null;
  let skipClick = false;
  let undoToken = null;
  const star = bar.querySelector("[data-select-star]");
  const starred = (photo) => { const mark = photo.closest("li").querySelector("[data-reference-remove]"); return Boolean(mark && !mark.hidden); };
  const refresh = () => {
    photos.forEach((photo) => photo.classList.toggle("is-picked", chosen.has(photo)));
    count.textContent = `${chosen.size} selected`;
    if (star) {
      const adding = [...chosen].filter((photo) => !starred(photo)).length;
      star.hidden = !adding || photos.filter(starred).length + adding > 10;
    }
    bar.hidden = !selecting;
    days.forEach((day) => { day.hidden = !selecting; });
    document.body.classList.toggle("is-selecting", selecting);
  };
  const stop = () => { selecting = false; chosen.clear(); panel.hidden = true; refresh(); };
  const pick = (photo) => { if (chosen.has(photo)) chosen.delete(photo); else chosen.add(photo); refresh(); };
  photos.forEach((photo) => {
    photo.addEventListener("pointerdown", () => {
      clearTimeout(pressed);
      pressed = setTimeout(() => { selecting = true; skipClick = true; chosen.add(photo); refresh(); navigator.vibrate?.(20); }, 450);
    });
    ["pointerup", "pointerleave", "pointercancel", "pointermove"].forEach((name) => photo.addEventListener(name, (event) => { if (name !== "pointermove" || Math.abs(event.movementX) + Math.abs(event.movementY) > 6) clearTimeout(pressed); }));
    photo.addEventListener("contextmenu", (event) => event.preventDefault());
    photo.addEventListener("click", (event) => {
      if (!selecting && !skipClick) return;
      event.preventDefault();
      event.stopImmediatePropagation();
      if (skipClick) { skipClick = false; return; }
      pick(photo);
    }, true);
  });
  days.forEach((day) => day.addEventListener("click", () => {
    const group = [...day.closest(".photo-day").nextElementSibling.querySelectorAll(".photo[data-ref]")];
    const all = group.every((photo) => chosen.has(photo));
    group.forEach((photo) => (all ? chosen.delete(photo) : chosen.add(photo)));
    refresh();
  }));
  bar.querySelector("[data-select-cancel]").addEventListener("click", stop);
  bar.querySelector("[data-claude-share]")?.addEventListener("click", () => {
    panel.hidden = true;
    shareWithClaude([...chosen].map((photo) => photo.dataset.ref), (words) => { count.textContent = words || `${chosen.size} selected`; });
  });
  star?.addEventListener("click", () => {
    const picked = [...chosen].filter((photo) => !starred(photo) && photo.dataset.id);
    stop();
    picked.forEach((photo) => setReference(photo, true));
  });
  menuButton.addEventListener("click", () => { panel.hidden = !panel.hidden; menuButton.setAttribute("aria-expanded", String(!panel.hidden)); });
  const run = async (action, extra = {}) => {
    if (!chosen.size) return;
    const body = new FormData();
    chosen.forEach((photo) => body.append("refs", photo.dataset.ref));
    body.append("action", action);
    Object.entries(extra).forEach(([key, value]) => body.append(key, value));
    panel.hidden = true;
    const response = await fetch("/photos/bulk", { method: "POST", body }).catch(() => null);
    toast.hidden = false;
    if (!response || !response.ok) { message.textContent = "That didn't save. Please try again."; undoToken = null; return; }
    const result = await response.json();
    undoToken = result.undo;
    toast.querySelector("[data-select-undo]").hidden = !undoToken;
    const words = { move: "Moved", tag: "Tagged", like: "Liked", unlike: "Removed the Like from", public: "Made public", private: "Made private", delete: "Deleted", album: "Added to the album", background: "Added to Backgrounds:", not_background: "Taken out of Backgrounds:" }[action];
    message.textContent = `${words} ${result.done} photo${result.done === 1 ? "" : "s"}${result.skipped ? `, ${result.skipped} skipped because they have a Like or are public` : ""}.`;
    chosen.forEach((photo) => {
      if (["background", "not_background"].includes(action)) photo.dataset.background = action === "background" ? "1" : "";
      if (["move", "delete", "not_background"].includes(action)) photo.closest("li").hidden = true;
      if (["like", "unlike", "public", "private"].includes(action)) {
        const name = action.includes("like") ? "liked" : "public";
        const value = action === "like" || action === "public" ? "1" : "";
        photo.dataset[name] = value;
        photo.querySelector(`.flag-${name}`)?.toggleAttribute("hidden", !value);
      }
    });
    stop();
  };
  bar.querySelectorAll("[data-bulk]").forEach((button) => button.addEventListener("click", async () => {
    const action = button.dataset.bulk;
    if (action !== "album") { run(action); return; }
    if (!collect) return;
    const form = collect.querySelector("[data-collect-form]");
    const albums = form.querySelector("[data-collect-album]");
    const response = await fetch("/albums/choices").catch(() => null);
    const list = response && response.ok ? await response.json() : [];
    albums.replaceChildren(...list.map((album) => new Option(album.name, album.id)), new Option("A new album", "new"));
    albums.value = list.length ? String(list[0].id) : "new";
    albums.dispatchEvent(new Event("change"));
    form.dataset.bulk = "1";
    collect.showModal();
  }));
  if (collect) {
    const form = collect.querySelector("[data-collect-form]");
    form.addEventListener("submit", (event) => {
      if (form.dataset.bulk !== "1") return;
      event.preventDefault();
      const data = new FormData(form);
      form.dataset.bulk = "";
      collect.close();
      run("album", data.get("album_id") === "new" ? { new_name: data.get("new_name") || "" } : { album_id: data.get("album_id") });
    });
    collect.addEventListener("close", () => { form.dataset.bulk = ""; });
  }
  bar.querySelectorAll("[data-bulk-dog]").forEach((select) => select.addEventListener("change", () => {
    if (!select.value) return;
    const target = select.value;
    select.selectedIndex = 0;
    select.dispatchEvent(new Event("refresh"));
    run(select.dataset.bulkDog, { target });
  }));
  toast.querySelector("[data-select-undo]").addEventListener("click", async () => {
    if (!undoToken) return;
    const body = new FormData();
    body.append("token", undoToken);
    await fetch("/undo", { method: "POST", body }).catch(() => null);
    location.reload();
  });
  toast.querySelector("[data-select-done]").addEventListener("click", () => location.reload());
  refresh();
});

document.querySelectorAll("[data-cover-editor]").forEach((editor) => {
  const frame = editor.querySelector("[data-cover-frame]");
  const image = editor.querySelector("[data-cover-image]");
  const form = editor.querySelector("form");
  const width = Number(editor.dataset.width);
  const height = Number(editor.dataset.height);
  const short = Math.min(width, height);
  let zoom = editor.dataset.size ? 1 / Number(editor.dataset.size) : 1;
  let left = editor.dataset.left ? Number(editor.dataset.left) : (width - short) / 2 / width;
  let top = editor.dataset.top ? Number(editor.dataset.top) : (height - short) / 2 / height;
  const clamp = () => {
    const side = short / zoom;
    left = Math.min(Math.max(left, 0), (width - side) / width);
    top = Math.min(Math.max(top, 0), (height - side) / height);
  };
  const draw = () => {
    clamp();
    const scale = frame.clientWidth / (short / zoom);
    image.style.width = `${width * scale}px`;
    image.style.height = `${height * scale}px`;
    image.style.transform = `translate(${-left * width * scale}px, ${-top * height * scale}px)`;
    form.elements.left.value = left.toFixed(4);
    form.elements.top.value = top.toFixed(4);
    form.elements.size.value = (1 / zoom).toFixed(4);
  };
  const zoomTo = (next) => {
    const before = short / zoom;
    zoom = Math.min(Math.max(next, 1), 5);
    const after = short / zoom;
    left += (before - after) / 2 / width;
    top += (before - after) / 2 / height;
    draw();
  };
  const pointers = new Map();
  let spread = 0;
  frame.addEventListener("pointerdown", (event) => { frame.setPointerCapture(event.pointerId); pointers.set(event.pointerId, { x: event.clientX, y: event.clientY }); });
  frame.addEventListener("pointermove", (event) => {
    if (!pointers.has(event.pointerId)) return;
    const last = pointers.get(event.pointerId);
    pointers.set(event.pointerId, { x: event.clientX, y: event.clientY });
    if (pointers.size === 2) {
      const [a, b] = [...pointers.values()];
      const now = Math.hypot(a.x - b.x, a.y - b.y);
      if (spread) zoomTo(zoom * (now / spread));
      spread = now;
      return;
    }
    const scale = frame.clientWidth / (short / zoom);
    left -= (event.clientX - last.x) / scale / width;
    top -= (event.clientY - last.y) / scale / height;
    draw();
  });
  ["pointerup", "pointercancel"].forEach((name) => frame.addEventListener(name, (event) => { pointers.delete(event.pointerId); spread = 0; }));
  frame.addEventListener("wheel", (event) => { event.preventDefault(); zoomTo(zoom * (event.deltaY < 0 ? 1.08 : 1 / 1.08)); }, { passive: false });
  addEventListener("resize", draw);
  if (image.complete) draw(); else image.addEventListener("load", draw);
  draw();
});

function referenceGroup(day) {
  const header = [...document.querySelectorAll(".photo-day[data-day]")].find((item) => item.dataset.day === day);
  return header?.nextElementSibling?.matches("ul.photo-grid") ? header.nextElementSibling : null;
}

function placeReference(item, on) {
  const target = on ? referenceGroup("Reference photos") : referenceGroup(item.dataset.homeDay);
  item.classList.add("is-moving");
  setTimeout(() => {
    if (target) target.prepend(item);
    item.classList.remove("is-moving");
  }, 220);
}

function starFor(item, photoId) {
  let star = item.querySelector("[data-reference-remove]");
  if (!star) {
    star = document.createElement("button");
    star.type = "button";
    star.className = "reference-star";
    star.dataset.referenceRemove = photoId;
    star.setAttribute("aria-label", "Stop using as reference");
    star.innerHTML = '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M12 3l2.6 5.6 6 .7-4.5 4.1 1.2 6L12 16.4 6.7 19.4l1.2-6L3.4 9.3l6-.7z"/></svg>';
    item.append(star);
  }
  return star;
}

async function setReference(photo, on) {
  const item = photo.closest("li");
  const before = photo.dataset.reference || "";
  photo.dataset.reference = on ? "1" : "";
  if (on) starFor(item, photo.dataset.id).hidden = false;
  else item.querySelector("[data-reference-remove]")?.setAttribute("hidden", "");
  placeReference(item, on);
  const body = new FormData();
  body.append("value", on ? "1" : "");
  const response = await fetch(`/photos/${photo.dataset.id}/reference`, { method: "POST", body }).catch(() => null);
  if (response && response.ok) return true;
  photo.dataset.reference = before;
  const star = item.querySelector("[data-reference-remove]");
  if (star) star.hidden = !before;
  placeReference(item, Boolean(before));
  const result = response ? await response.json().catch(() => ({})) : {};
  const notice = document.createElement("p");
  notice.className = "reference-error";
  notice.textContent = result.error === "full" ? "This dog already has 10 reference photos." : result.error === "no_face" ? "The app hasn't found this dog in the photo yet." : "That didn't save. Please try again.";
  item.append(notice);
  setTimeout(() => notice.remove(), 3000);
  return false;
}

document.addEventListener("click", (event) => {
  const star = event.target.closest("[data-reference-remove]");
  if (!star) return;
  event.preventDefault();
  event.stopPropagation();
  const photo = star.closest("li")?.querySelector(".photo[data-id]");
  if (photo) setReference(photo, false);
});

document.querySelectorAll(".sheet").forEach((sheet) => {
  const holder = sheet.closest("details");
  const scrim = document.createElement("div");
  const pages = [...sheet.querySelectorAll("[data-sheet-page]")];
  const motion = !matchMedia("(prefers-reduced-motion: reduce)").matches;
  let startY = null;
  let moved = 0;
  scrim.className = "sheet-scrim";
  sheet.before(scrim);
  const isOpen = () => (holder ? holder.open : !sheet.hidden);
  const close = () => {
    if (holder) holder.open = false;
    else { sheet.hidden = true; sheet.parentElement.querySelector("[aria-expanded]")?.setAttribute("aria-expanded", "false"); }
  };
  const go = (name, back) => pages.forEach((page) => {
    page.hidden = page.dataset.sheetPage !== name;
    if (!page.hidden && motion) page.animate([{ transform: `translateX(${back ? -24 : 24}px)`, opacity: 0 }, { transform: "none", opacity: 1 }], { duration: 250, easing: "cubic-bezier(0.05, 0.7, 0.1, 1)" });
  });
  new MutationObserver(() => {
    scrim.classList.toggle("is-open", isOpen());
    if (isOpen()) { sheet.scrollTop = 0; if (motion) sheet.animate(holder && matchMedia("(min-width: 900px)").matches ? [{ transform: "translateY(-8px) scale(0.98)", opacity: 0 }, { transform: "none", opacity: 1 }] : [{ transform: "translateY(100%)" }, { transform: "none" }], { duration: holder && matchMedia("(min-width: 900px)").matches ? 200 : 300, easing: "cubic-bezier(0.05, 0.7, 0.1, 1)" }); }
    else pages.forEach((page) => { page.hidden = page.dataset.sheetPage !== "main"; });
  }).observe(holder || sheet, { attributes: true, attributeFilter: [holder ? "open" : "hidden"] });
  scrim.addEventListener("click", (event) => { event.stopPropagation(); close(); });
  sheet.addEventListener("click", (event) => {
    const target = event.target.closest("[data-sheet-go]");
    if (!target) return;
    event.stopPropagation();
    go(target.dataset.sheetGo, target.dataset.sheetGo === "main");
    sheet.scrollTop = 0;
  });
  sheet.addEventListener("keydown", (event) => { if (event.key === "Escape" && !holder) { event.stopPropagation(); close(); } });
  sheet.addEventListener("touchstart", (event) => { startY = sheet.scrollTop <= 0 || event.target.closest(".sheet-handle") ? event.touches[0].clientY : null; moved = 0; }, { passive: true });
  sheet.addEventListener("touchmove", (event) => {
    if (startY === null || event.target.closest(".dog-picker-panel")) return;
    moved = Math.max(0, event.touches[0].clientY - startY);
    sheet.style.transition = "none";
    sheet.style.transform = moved ? `translateY(${moved}px)` : "";
  }, { passive: true });
  sheet.addEventListener("touchend", () => {
    if (startY === null) return;
    startY = null;
    sheet.style.transition = "";
    sheet.style.transform = "";
    if (moved > 90) close();
  });
});

document.querySelectorAll("[data-card-open]").forEach((button) => {
  button.addEventListener("click", () => {
    const sheet = document.getElementById(button.dataset.cardOpen);
    if (!sheet) return;
    sheet.showModal();
    const field = sheet.querySelector("[data-open-focus]");
    if (field) {
      field.focus({ preventScroll: true });
      field.select();
    }
  });
});

document.querySelectorAll("dialog.card-sheet").forEach((sheet) => {
  sheet.querySelectorAll("[data-card-close]").forEach((button) => button.addEventListener("click", () => sheet.close()));
  sheet.addEventListener("click", (event) => { if (event.target === sheet) sheet.close(); });
});

document.querySelectorAll("[data-board-live]").forEach((marker) => {
  let version = "";
  const busy = () => document.querySelector("dialog[open], .dragging") || ["INPUT", "SELECT", "TEXTAREA"].includes(document.activeElement?.tagName) || document.querySelector("details.task-more[open]");
  const check = async () => {
    if (document.hidden) return;
    const response = await fetch(marker.dataset.boardLive, { headers: { accept: "application/json" } }).catch(() => null);
    if (!response || !response.ok) return;
    const { version: latest } = await response.json();
    if (version && latest !== version && !busy()) {
      sessionStorage.setItem("board-scroll", String(window.scrollY));
      location.reload();
      return;
    }
    version = latest;
  };
  const saved = sessionStorage.getItem("board-scroll");
  if (saved) { window.scrollTo(0, Number(saved)); sessionStorage.removeItem("board-scroll"); }
  check();
  setInterval(check, 15000);
  document.addEventListener("visibilitychange", () => { if (!document.hidden) check(); });
});

document.querySelectorAll("form[data-board-form], .status-picker form, .restock form").forEach((form) => {
  form.addEventListener("submit", () => sessionStorage.setItem("board-scroll", String(window.scrollY)));
});

document.querySelectorAll("[data-kanban]").forEach((board) => {
  let dragging = null;
  let justDragged = false;
  const nextColumn = { todo: "doing", doing: "done" };
  const quickFace = { todo: ["Start", "i-next"], doing: ["Done", "i-check"] };
  const listOf = (column) => board.querySelector(`ul[data-column="${column}"]`);
  const shape = (task, column) => {
    const rank = task.querySelector(".task-rank");
    if (rank) {
      rank.classList.toggle("tcard-done", column === "done");
      if (column === "done") rank.innerHTML = '<svg class="icon"><use href="#i-check"/></svg>';
    }
    let form = task.querySelector(".tcard-quick");
    if (column === "done") { if (form) { task._quick = form; form.remove(); } return; }
    if (!form) {
      form = task._quick || Object.assign(document.createElement("form"), { method: "post", className: "tcard-quick", innerHTML: '<input type="hidden" name="next" value="/?tab=tasks"><input type="hidden" name="column"><button type="submit" class="kc-next"></button>' });
      form.action = `/board/tasks/${task.dataset.task}`;
      task.append(form);
    }
    form.querySelector("[name=column]").value = nextColumn[column];
    const button = form.querySelector("button");
    button.className = column === "doing" ? "kc-next kc-next-done" : "kc-next";
    button.innerHTML = `${quickFace[column][0]}<svg class="icon" aria-hidden="true"><use href="#${quickFace[column][1]}"/></svg>`;
  };
  const tally = () => {
    let open = 0;
    board.querySelectorAll(".lane").forEach((lane) => {
      const list = lane.querySelector("[data-column]");
      const items = [...list.querySelectorAll("[data-task]")];
      const all = items.length + list.querySelectorAll("[data-thaw]").length;
      if (list.dataset.column !== "done") items.forEach((item, index) => { const rank = item.querySelector(".task-rank"); if (rank) rank.textContent = String(index + 1); });
      if (list.dataset.column !== "done") open += items.length;
      const count = lane.querySelector(".lane-count");
      if (count) count.textContent = String(all);
      let empty = lane.querySelector(".task-empty");
      if (!empty) { empty = Object.assign(document.createElement("p"), { className: "task-empty", textContent: "Nothing here." }); lane.append(empty); }
      empty.hidden = all > 0;
    });
    const tab = document.querySelector(".board-tabs .tab-count");
    if (tab) tab.textContent = String(open);
  };
  const flip = (change, moving) => {
    const cards = [...board.querySelectorAll("[data-task], [data-thaw]")];
    const before = new Map(cards.map((card) => [card, card.getBoundingClientRect()]));
    change();
    if (matchMedia("(prefers-reduced-motion: reduce)").matches) return;
    cards.forEach((card) => {
      const from = before.get(card);
      const to = card.getBoundingClientRect();
      const dx = from.left - to.left;
      const dy = from.top - to.top;
      if (card === moving) {
        card.animate([{ transform: `translate(${dx}px, ${dy}px) scale(1.04)`, zIndex: 20 }, { transform: "translate(0, 0) scale(1.04)", offset: 0.7 }, { transform: "none" }], { duration: 520, easing: "cubic-bezier(0.34, 1.4, 0.64, 1)" });
      } else if (dx || dy) {
        card.animate([{ transform: `translate(${dx}px, ${dy}px)` }, { transform: "none" }], { duration: 420, easing: "cubic-bezier(0.34, 1.3, 0.64, 1)" });
      }
    });
  };
  const moveTask = (task, column, position, placeholder) => {
    const fromList = task.parentElement;
    const fromColumn = task.dataset.col || fromList.dataset.column;
    const fromNext = placeholder ? null : task.nextElementSibling;
    const origin = placeholder ? task._origin : { list: fromList, next: fromNext, column: fromColumn };
    flip(() => {
      if (placeholder) {
        placeholder.replaceWith(task);
        task.classList.remove("dragging");
        task.style.cssText = "";
      } else {
        const list = listOf(column);
        const others = [...list.querySelectorAll("[data-task]")].filter((item) => item !== task);
        const at = position ? others[position - 1] : column === "done" ? others[0] : null;
        if (at) at.before(task); else list.append(task);
      }
      task.dataset.col = column;
      shape(task, column);
      tally();
    }, task);
    const body = new FormData();
    body.append("column", column);
    if (position) body.append("position", String(position));
    fetch(`/board/tasks/${task.dataset.task}`, { method: "POST", body, headers: { accept: "application/json" } })
      .then((response) => { if (!response.ok || !(response.headers.get("content-type") || "").includes("json")) throw new Error(); })
      .catch(() => {
        flip(() => {
          if (origin.next && origin.next.parentElement === origin.list) origin.next.before(task); else origin.list.append(task);
          task.dataset.col = origin.column;
          shape(task, origin.column);
          tally();
        }, task);
        boardToast("That didn't save. Check the connection and try again.");
      });
  };
  board.querySelectorAll("[data-task]").forEach((task) => { task.dataset.col = task.parentElement.dataset.column; });
  board.addEventListener("submit", (event) => {
    const thaw = event.target.closest("[data-thaw-form]");
    if (thaw) {
      event.preventDefault();
      const card = thaw.closest("[data-thaw]");
      const list = card.parentElement;
      const next = card.nextElementSibling;
      flip(() => { card.remove(); tally(); }, null);
      fetch(thaw.action, { method: "POST", body: new FormData(thaw), headers: { accept: "application/json" } })
        .then((response) => { if (!response.ok || !(response.headers.get("content-type") || "").includes("json")) throw new Error(); })
        .catch(() => {
          flip(() => { if (next && next.parentElement === list) next.before(card); else list.prepend(card); tally(); }, null);
          boardToast("That didn't save. Check the connection and try again.");
        });
      return;
    }
    const form = event.target.closest(".tcard-quick");
    if (!form) return;
    event.preventDefault();
    const task = form.closest("[data-task]");
    moveTask(task, form.querySelector("[name=column]").value, null, null);
  });
  const startDrag = (task, x, y) => {
    const box = task.getBoundingClientRect();
    const offsetY = y - box.top;
    const offsetX = x - box.left;
    const placeholder = document.createElement("li");
    placeholder.className = "task-placeholder";
    placeholder.style.height = `${box.height}px`;
    task._origin = { list: task.parentElement, next: task.nextElementSibling, column: task.dataset.col };
    task.after(placeholder);
    task.classList.add("dragging");
    task.style.width = `${box.width}px`;
    navigator.vibrate?.(15);
    const place = (px, py) => {
      task.style.left = `${px - offsetX}px`;
      task.style.top = `${py - offsetY}px`;
      const list = document.elementFromPoint(px, py)?.closest(".lane")?.querySelector("[data-column]");
      board.querySelectorAll(".lane").forEach((lane) => lane.classList.toggle("drop-target", lane.contains(list)));
      if (!list) return;
      const after = [...list.querySelectorAll("[data-task]:not(.dragging)")].find((item) => py < item.getBoundingClientRect().top + item.offsetHeight / 2);
      if (after) after.before(placeholder); else list.append(placeholder);
    };
    place(x, y);
    let pointer = { x, y };
    const edge = () => {
      if (!dragging) return;
      const step = pointer.y < 80 ? -14 : pointer.y > window.innerHeight - 80 ? 14 : 0;
      if (step) { window.scrollBy(0, step); place(pointer.x, pointer.y); }
      requestAnimationFrame(edge);
    };
    dragging = {
      move(px, py) {
        pointer = { x: px, y: py };
        place(px, py);
      },
      drop() {
        dragging = null;
        justDragged = true;
        setTimeout(() => { justDragged = false; }, 400);
        board.querySelectorAll(".lane").forEach((lane) => lane.classList.remove("drop-target"));
        const list = placeholder.parentElement;
        const position = [...list.children].filter((item) => item.matches("[data-task]:not(.dragging)") || item === placeholder).indexOf(placeholder) + 1;
        moveTask(task, list.dataset.column, position, placeholder);
      },
    };
    requestAnimationFrame(edge);
  };

  board.querySelectorAll("[data-task]").forEach((task) => {
    if (!task.querySelector("[data-grip]")) return;
    task.addEventListener("pointerdown", (event) => {
      if (event.button > 0 || event.target.closest(".tcard-quick") || dragging) return;
      const onGrip = event.target.closest("[data-grip]");
      const touch = event.pointerType !== "mouse";
      const start = { x: event.clientX, y: event.clientY };
      let last = start;
      let hold = null;
      const cleanup = () => {
        clearTimeout(hold);
        task.classList.remove("task-holding");
        document.removeEventListener("pointermove", move);
        document.removeEventListener("pointerup", up);
        document.removeEventListener("pointercancel", cancel);
      };
      const begin = () => {
        hold = null;
        task.classList.remove("task-holding");
        startDrag(task, last.x, last.y);
      };
      const move = (moveEvent) => {
        last = { x: moveEvent.clientX, y: moveEvent.clientY };
        if (dragging) { dragging.move(last.x, last.y); return; }
        const far = Math.hypot(last.x - start.x, last.y - start.y);
        if (touch && hold && far > 8) { cleanup(); return; }
        if (!touch && far > 6) begin();
      };
      const up = () => { cleanup(); if (dragging) dragging.drop(); };
      const cancel = () => {
        cleanup();
        if (dragging) dragging.drop();
      };
      document.addEventListener("pointermove", move);
      document.addEventListener("pointerup", up);
      document.addEventListener("pointercancel", cancel);
      if (onGrip) { event.preventDefault(); begin(); return; }
      if (touch) {
        task.classList.add("task-holding");
        hold = setTimeout(begin, 350);
      }
    });
    task.addEventListener("click", (event) => {
      if (justDragged) { event.preventDefault(); event.stopImmediatePropagation(); }
    }, true);
    task.addEventListener("contextmenu", (event) => { if (dragging || task.classList.contains("task-holding")) event.preventDefault(); });
  });

  document.addEventListener("touchmove", (event) => { if (dragging) event.preventDefault(); }, { passive: false });
});

function boardToast(text) {
  let toast = document.querySelector(".board-toast");
  if (!toast) {
    toast = Object.assign(document.createElement("p"), { className: "board-toast", role: "status" });
    document.body.append(toast);
  }
  toast.textContent = text;
  toast.classList.add("is-shown");
  clearTimeout(toast._timer);
  toast._timer = setTimeout(() => toast.classList.remove("is-shown"), 4000);
}

document.querySelectorAll("form[data-board-form]").forEach((form) => {
  form.addEventListener("submit", (event) => {
    const card = form.closest(".kc");
    if (!card) return;
    event.preventDefault();
    const statusField = form.querySelector("[name=status]");
    const status = statusField.value;
    const calm = matchMedia("(prefers-reduced-motion: reduce)").matches;
    const bump = (selector, by) => { const number = document.querySelector(`.board-counts ${selector} strong`); if (number) number.textContent = String(Number(number.textContent) + by); };
    const name = card.querySelector(".kc-text strong")?.textContent || "";
    const face = card.querySelector(".kc-open");
    const body = new FormData(form);
    const send = fetch(form.action, { method: "POST", body, headers: { accept: "application/json" } })
      .then((response) => { if (!response.ok || !(response.headers.get("content-type") || "").includes("json")) throw new Error(); });
    const failed = () => {
      boardToast("That didn't save. The board will reload.");
      setTimeout(() => location.reload(), 1500);
    };
    if (status === "ready") {
      card.classList.replace("kc-pending", "kc-ready");
      const text = card.querySelector(".kc-text");
      let state = text.querySelector(".kc-state");
      if (!state) { state = Object.assign(document.createElement("span"), { className: "kc-state" }); text.append(state); }
      state.textContent = "Ready to carry";
      statusField.value = "fed";
      const button = form.querySelector("button");
      button.innerHTML = 'Fed<svg class="icon" aria-hidden="true"><use href="#i-next"/></svg>';
      button.setAttribute("aria-label", `Mark ${name} fed`);
      bump(".count-pending", -1);
      bump(".count-ready", 1);
      if (!calm) card.animate([{ transform: "scale(1)" }, { transform: "scale(1.035)", offset: 0.35 }, { transform: "scale(0.99)", offset: 0.7 }, { transform: "scale(1)" }], { duration: 420, easing: "ease-out" });
      send.catch(failed);
      return;
    }
    const back = document.createElement("button");
    back.type = "button";
    back.className = "kc-open kc-back";
    back.dataset.cardOpen = face.dataset.cardOpen;
    back.setAttribute("aria-label", `${name}, fed`);
    const dates = face.querySelector(".kc-dates")?.cloneNode(true);
    back.innerHTML = '<span class="kc-body"><span class="kc-text"><strong></strong></span><span class="kc-fed-mark"><svg class="icon" aria-hidden="true"><use href="#i-check"/></svg>Fed</span></span>';
    back.querySelector("strong").textContent = name;
    if (dates) back.querySelector(".kc-body").prepend(dates);
    back.addEventListener("click", () => document.getElementById(back.dataset.cardOpen)?.showModal());
    const swap = () => {
      face.replaceWith(back);
      form.remove();
      card.classList.remove("kc-ready", "kc-pending");
      card.classList.add("kc-fed");
      if (!calm) back.animate([{ transform: "perspective(900px) rotateY(-90deg)" }, { transform: "perspective(900px) rotateY(8deg)", offset: 0.7 }, { transform: "perspective(900px) rotateY(0)" }], { duration: 380, easing: "ease-out" });
    };
    bump(card.classList.contains("kc-skipped") ? ".count-skipped" : ".count-ready", -1);
    bump(".count-fed", 1);
    if (calm) swap();
    else face.animate([{ transform: "perspective(900px) rotateY(0)" }, { transform: "perspective(900px) rotateY(90deg)" }], { duration: 200, easing: "ease-in" }).finished.then(swap);
    send.catch(failed);
  });
});

document.querySelectorAll(".status-picker form, .skip-sheet form").forEach((form) => {
  form.addEventListener("submit", () => {
    if (["fed", "skipped"].includes(form.querySelector("[name=status]")?.value)) sessionStorage.setItem("board-flip", form.querySelector("[name=dog_id]").value);
  });
});

(() => {
  const flipped = sessionStorage.getItem("board-flip");
  if (!flipped) return;
  sessionStorage.removeItem("board-flip");
  const card = document.querySelector(`.kc-fed[data-dog="${flipped}"], .kc-skipped[data-dog="${flipped}"]`);
  if (card) card.classList.add("kc-flip-in");
})();

(() => {
  const body = document.querySelector("[data-display]");
  if (!body) return;
  const holder = document.querySelector("[data-live-root]");
  const state = document.querySelector("[data-live-state]");
  const stateText = document.querySelector("[data-live-text]");
  const clock = document.querySelector("[data-clock]");
  const dateLine = document.querySelector("[data-date]");
  const zone = body.dataset.tz;
  const every = Math.max(10, Number(body.dataset.refresh) || 30) * 1000;
  const startedAt = Date.now();
  const reloadAfter = Math.max(1, Number(body.dataset.reloadHours) || 6) * 3600 * 1000;
  const calm = matchMedia("(prefers-reduced-motion: reduce)").matches;
  let failures = 0;

  const tick = () => {
    const parts = new Intl.DateTimeFormat("en-US", { hour: "numeric", minute: "2-digit", timeZone: zone }).formatToParts(new Date());
    const value = (type) => parts.find((part) => part.type === type)?.value || "";
    clock.innerHTML = `${value("hour")}:${value("minute")}<small>${value("dayPeriod")}</small>`;
    dateLine.textContent = new Intl.DateTimeFormat("en-US", { weekday: "long", month: "long", day: "numeric", timeZone: zone }).format(new Date());
  };
  tick();
  setInterval(tick, 5000);

  const show = (kind, text) => {
    state.dataset.liveState = kind;
    stateText.textContent = text;
  };

  const plain = (html) => html.replace(/ src="[^"]*"/g, "").replace(/\s?dsp-(flip|enter|bump|fade-in)/g, "").replace(/ class=""/g, "");
  const counts = (root) => new Map([...root.querySelectorAll("[data-count]")].map((element) => [element.dataset.count, element.textContent]));

  const swap = (fresh) => {
    const current = holder.querySelector(".dsp-root");
    const sameShape = current && [...current.querySelectorAll("[data-region]")].map((r) => r.dataset.region).join() === [...fresh.querySelectorAll("[data-region]")].map((r) => r.dataset.region).join();
    if (!current || !sameShape) {
      fresh.classList.add("dsp-fade-in");
      holder.replaceChildren(fresh);
      return;
    }
    const oldCounts = counts(current);
    current.querySelectorAll("[data-region]").forEach((region) => {
      const next = fresh.querySelector(`[data-region="${region.dataset.region}"]`);
      if (!next || plain(next.innerHTML) === plain(region.innerHTML)) return;
      const before = new Map([...region.querySelectorAll("[data-key]")].map((element) => [element.dataset.key, plain(element.outerHTML)]));
      const marks = [...next.querySelectorAll("[data-key]")].map((element) => [element, before.has(element.dataset.key) ? (before.get(element.dataset.key) === plain(element.outerHTML) ? "" : "dsp-flip") : "dsp-enter"]);
      const adopted = document.importNode(next, true);
      region.replaceWith(adopted);
      if (calm) return;
      const keyed = [...adopted.querySelectorAll("[data-key]")];
      marks.forEach(([element, mark], index) => { if (mark && keyed[index]) keyed[index].classList.add(mark); });
    });
    if (calm) return;
    holder.querySelectorAll("[data-count]").forEach((element) => {
      if (oldCounts.has(element.dataset.count) && oldCounts.get(element.dataset.count) !== element.textContent) element.classList.add("dsp-bump");
    });
  };

  const poll = async () => {
    const response = await fetch(body.dataset.display, { headers: { accept: "text/html" }, cache: "no-store", credentials: "same-origin" }).catch(() => null);
    if (!response || !response.ok) {
      failures += 1;
      if (failures >= 2) show("lost", "Reconnecting");
      return;
    }
    if (response.redirected && new URL(response.url).pathname.startsWith("/login")) {
      show("out", "Signed out: sign in again on this screen");
      return;
    }
    const fresh = new DOMParser().parseFromString(await response.text(), "text/html").querySelector(".dsp-root");
    if (!fresh) return;
    failures = 0;
    show("ok", "Live");
    const current = holder.querySelector(".dsp-root");
    if (current && (fresh.dataset.asset !== current.dataset.asset || fresh.dataset.round !== current.dataset.round || Date.now() - startedAt > reloadAfter)) {
      location.reload();
      return;
    }
    swap(fresh);
  };
  setInterval(poll, every);
  document.addEventListener("visibilitychange", () => { if (!document.hidden) poll(); });

  let lock = null;
  const keepAwake = async () => {
    if (lock || document.hidden || !("wakeLock" in navigator)) return;
    lock = await navigator.wakeLock.request("screen").catch(() => null);
    lock?.addEventListener("release", () => { lock = null; });
  };
  keepAwake();
  document.addEventListener("visibilitychange", keepAwake);
  document.addEventListener("pointerdown", keepAwake);

  let idle;
  const wake = () => {
    document.body.classList.remove("dsp-idle");
    clearTimeout(idle);
    idle = setTimeout(() => document.body.classList.add("dsp-idle"), 3000);
  };
  document.addEventListener("pointermove", wake);
  wake();
})();

document.querySelectorAll("[data-who-pick]").forEach((pick) => {
  const input = pick.querySelector("input");
  const list = pick.querySelector(".who-list");
  const crew = document.getElementById("crew");
  const names = crew ? [...crew.options].map((option) => option.value) : [];
  const required = pick.dataset.whoPick === "required";
  let active = -1;
  const place = (event) => {
    if (list.hidden || (event && event.target === list)) return;
    const box = input.getBoundingClientRect();
    const view = window.visualViewport ? visualViewport.height : innerHeight;
    const below = view - box.bottom - 12;
    const above = box.top - 12;
    const up = below < 180 && above > below;
    Object.assign(list.style, { position: "fixed", left: "0px", top: "0px", right: "auto", bottom: "auto", width: `${box.width}px`, maxHeight: `${Math.max(120, Math.min(260, up ? above : below))}px` });
    const origin = list.getBoundingClientRect();
    list.style.left = `${box.left - origin.left}px`;
    list.style.top = `${(up ? box.top - 4 - list.offsetHeight : box.bottom + 4) - origin.top}px`;
  };
  const close = () => {
    list.hidden = true;
    input.setAttribute("aria-expanded", "false");
    active = -1;
    removeEventListener("scroll", place, true);
    removeEventListener("resize", place);
  };
  pick.closest("dialog")?.addEventListener("animationend", () => place());
  list.addEventListener("mousedown", (event) => event.preventDefault());
  list.addEventListener("wheel", (event) => event.stopPropagation(), { passive: true });
  list.addEventListener("touchmove", (event) => event.stopPropagation(), { passive: true });
  const choose = (value) => {
    input.value = value;
    close();
    input.dispatchEvent(new Event("change", { bubbles: true }));
    if (pick.hasAttribute("data-who-save") && input.form && (value || !required)) input.form.requestSubmit();
  };
  const mark = () => [...list.children].forEach((item, index) => item.classList.toggle("is-active", index === active));
  const open = () => {
    const typed = input.value.trim();
    const shown = names.filter((name) => name.toLowerCase().includes(typed.toLowerCase()));
    const options = (required ? [] : [{ label: "Anyone", value: "", quiet: true }]).concat(shown.map((name) => ({ label: name, value: name })));
    if (typed && !names.some((name) => name.toLowerCase() === typed.toLowerCase())) options.push({ label: `New: ${typed}`, value: typed, add: true });
    list.replaceChildren(...options.map((option) => {
      const item = document.createElement("li");
      item.setAttribute("role", "option");
      item.textContent = option.label;
      if (option.quiet) item.classList.add("who-quiet");
      if (option.add) item.classList.add("who-new");
      item.addEventListener("mousedown", (event) => { event.preventDefault(); choose(option.value); });
      return item;
    }));
    if (!options.length) { close(); return; }
    list.hidden = false;
    place();
    addEventListener("scroll", place, true);
    addEventListener("resize", place);
    input.setAttribute("aria-expanded", "true");
    active = -1;
  };
  input.addEventListener("focus", open);
  input.addEventListener("input", open);
  input.addEventListener("blur", close);
  input.addEventListener("keydown", (event) => {
    const items = [...list.children];
    if (event.key === "ArrowDown" || event.key === "ArrowUp") {
      event.preventDefault();
      if (list.hidden) open();
      active = (active + (event.key === "ArrowDown" ? 1 : -1) + items.length) % items.length;
      mark();
    } else if (event.key === "Enter" && !list.hidden && active >= 0) {
      event.preventDefault();
      items[active].dispatchEvent(new MouseEvent("mousedown"));
    } else if (event.key === "Escape" && !list.hidden) {
      event.stopPropagation();
      close();
    }
  });
});

document.querySelectorAll("[data-connect][data-status-url]").forEach((steps) => {
  const status = steps.querySelector("[data-connect-status]");
  if (!status || status.classList.contains("is-on")) return;
  const check = async () => {
    const response = await fetch(steps.dataset.statusUrl, { headers: { accept: "application/json" }, cache: "no-store" }).catch(() => null);
    if (!response || !response.ok) return;
    const result = await response.json();
    if (!result.connected) return;
    clearInterval(timer);
    status.classList.add("is-on");
    status.innerHTML = '<svg class="icon" aria-hidden="true"><use href="#i-check"/></svg>';
    status.append(`Connected. InstaGod read photos ${result.used}.`);
    status.closest(".connect-step").classList.add("is-done");
  };
  const timer = setInterval(check, 5000);
});

document.querySelectorAll("[data-feed-drag]").forEach((steel) => {
  let dragging = null;
  let justDragged = false;
  const sections = () => [...steel.querySelectorAll("[data-zone]")];
  const calm = matchMedia("(prefers-reduced-motion: reduce)").matches;
  const reflow = (change) => {
    const cards = [...steel.querySelectorAll(".kc[data-dog]:not(.dragging)")];
    const before = new Map(cards.map((card) => [card, card.getBoundingClientRect()]));
    change();
    if (calm) return;
    cards.forEach((card) => {
      const from = before.get(card);
      const to = card.getBoundingClientRect();
      if (from.left !== to.left || from.top !== to.top) card.animate([{ transform: `translate(${from.left - to.left}px, ${from.top - to.top}px)` }, { transform: "none" }], { duration: 260, easing: "cubic-bezier(0.25, 0.9, 0.35, 1.15)" });
    });
  };
  const save = (card, from, to) => {
    const list = to.querySelector(".kc-grid");
    const body = new FormData();
    body.append("dog_id", card.dataset.dog);
    body.append("zone", to.dataset.zone);
    body.append("order", [...list.querySelectorAll(".kc[data-dog]")].map((item) => item.dataset.dog).join(","));
    fetch("/board/zone", { method: "POST", body, headers: { accept: "application/json" } })
      .then((response) => { if (!response.ok || !(response.headers.get("content-type") || "").includes("json")) throw new Error(); })
      .catch(() => {
        reflow(() => from.list.insertBefore(card, from.next && from.next.parentElement === from.list ? from.next : null));
        boardToast(`${card.querySelector("strong")?.textContent || "That dog"} didn't move. Check the connection and try again.`);
      });
  };
  const startDrag = (card, x, y) => {
    const box = card.getBoundingClientRect();
    const offset = { x: x - box.left, y: y - box.top };
    const from = { list: card.parentElement, next: card.nextElementSibling, section: card.closest("[data-zone]") };
    const placeholder = Object.assign(document.createElement("li"), { className: "kc-placeholder" });
    placeholder.style.height = `${box.height}px`;
    card.after(placeholder);
    card.classList.add("dragging");
    card.style.width = `${box.width}px`;
    navigator.vibrate?.(15);
    let target = from.section;
    let pointer = { x, y };
    const place = (px, py) => {
      card.style.left = `${px - offset.x}px`;
      card.style.top = `${py - offset.y}px`;
      const over = document.elementFromPoint(px, py)?.closest("[data-zone]");
      if (over) target = over;
      sections().forEach((section) => section.classList.toggle("drop-target", section === target));
      const list = target.querySelector(".kc-grid");
      const others = [...list.querySelectorAll(".kc[data-dog]:not(.dragging)")];
      const after = others.find((item) => {
        const rect = item.getBoundingClientRect();
        return py < rect.top || (py < rect.bottom && px < rect.left + rect.width / 2);
      }) || null;
      if (placeholder.parentElement === list && placeholder.nextElementSibling === after) return;
      if (after && after.previousElementSibling === placeholder) return;
      reflow(() => list.insertBefore(placeholder, after));
    };
    place(x, y);
    const edge = () => {
      if (!dragging) return;
      const step = pointer.y < 80 ? -14 : pointer.y > window.innerHeight - 80 ? 14 : 0;
      if (step) { window.scrollBy(0, step); place(pointer.x, pointer.y); }
      requestAnimationFrame(edge);
    };
    dragging = {
      move(px, py) { pointer = { x: px, y: py }; place(px, py); },
      drop() {
        dragging = null;
        justDragged = true;
        setTimeout(() => { justDragged = false; }, 400);
        sections().forEach((section) => section.classList.remove("drop-target"));
        const before = card.getBoundingClientRect();
        const moved = placeholder.parentElement !== from.list || (placeholder.previousElementSibling !== card && placeholder.nextElementSibling !== card);
        placeholder.replaceWith(card);
        card.classList.remove("dragging");
        card.style.cssText = "";
        const after = card.getBoundingClientRect();
        if (!calm) card.animate([{ transform: `translate(${before.left - after.left}px, ${before.top - after.top}px) scale(1.04)` }, { transform: "scale(1.04)", offset: 0.7 }, { transform: "none" }], { duration: 480, easing: "cubic-bezier(0.34, 1.4, 0.64, 1)" });
        if (moved) save(card, from, card.closest("[data-zone]"));
      },
    };
    requestAnimationFrame(edge);
  };
  steel.querySelectorAll(".kc[data-dog]").forEach((card) => {
    card.addEventListener("pointerdown", (event) => {
      if (event.button > 0 || event.target.closest(".kc-quick") || dragging) return;
      const touch = event.pointerType !== "mouse";
      const start = { x: event.clientX, y: event.clientY };
      let last = start;
      let hold = null;
      const cleanup = () => {
        clearTimeout(hold);
        card.classList.remove("kc-holding");
        document.removeEventListener("pointermove", move);
        document.removeEventListener("pointerup", up);
        document.removeEventListener("pointercancel", up);
      };
      const begin = () => { hold = null; card.classList.remove("kc-holding"); startDrag(card, last.x, last.y); };
      const move = (moveEvent) => {
        last = { x: moveEvent.clientX, y: moveEvent.clientY };
        if (dragging) { dragging.move(last.x, last.y); return; }
        const far = Math.hypot(last.x - start.x, last.y - start.y);
        if (touch && hold && far > 8) { cleanup(); return; }
        if (!touch && far > 6) begin();
      };
      const up = () => { cleanup(); if (dragging) dragging.drop(); };
      document.addEventListener("pointermove", move);
      document.addEventListener("pointerup", up);
      document.addEventListener("pointercancel", up);
      if (touch) { card.classList.add("kc-holding"); hold = setTimeout(begin, 350); }
    });
    card.addEventListener("click", (event) => { if (justDragged) { event.preventDefault(); event.stopImmediatePropagation(); } }, true);
    card.addEventListener("contextmenu", (event) => { if (dragging || card.classList.contains("kc-holding")) event.preventDefault(); });
  });
  document.addEventListener("touchmove", (event) => { if (dragging) event.preventDefault(); }, { passive: false });
});

document.querySelectorAll("[data-fridge]").forEach((card) => {
  const calm = matchMedia("(prefers-reduced-motion: reduce)").matches;
  const on = card.querySelector('[data-tabs="on"]');
  const off = card.querySelector('[data-tabs="off"]');
  card.querySelectorAll("[data-tab]").forEach((tab) => {
    tab.addEventListener("click", () => {
      const box = tab.querySelector("input");
      const from = tab.getBoundingClientRect();
      box.checked = !box.checked;
      const color = box.value;
      (box.checked ? on : off).append(tab);
      tab.setAttribute("aria-label", box.checked ? `Take off the ${color} tab` : `Stick the ${color} tab on`);
      if (calm) return;
      const to = tab.getBoundingClientRect();
      tab.animate([{ transform: `translate(${from.left - to.left}px, ${from.top - to.top}px) rotate(${box.checked ? -12 : 12}deg) scale(1.1)` }, { transform: `translateY(${box.checked ? -10 : 0}px) rotate(0) scale(1.05)`, offset: 0.75 }, { transform: getComputedStyle(tab).transform === "none" ? "none" : getComputedStyle(tab).transform }], { duration: 520, easing: "cubic-bezier(0.34, 1.3, 0.64, 1)" });
    });
  });
  const open = (sheet, trigger, turn) => {
    sheet.showModal();
    sheet.querySelector("textarea, input")?.focus({ preventScroll: true });
    if (calm) return;
    const from = trigger.getBoundingClientRect();
    const to = sheet.getBoundingClientRect();
    const scale = Math.max(0.08, from.width / to.width);
    sheet.animate([{ transform: `translate(${from.left + from.width / 2 - (to.left + to.width / 2)}px, ${from.top + from.height / 2 - (to.top + to.height / 2)}px) scale(${scale}) rotate(${turn}deg)`, opacity: 0.6 }, { transform: "none", opacity: 1 }], { duration: 420, easing: "cubic-bezier(0.25, 1, 0.4, 1.08)" });
  };
  const close = (sheet, trigger, turn, after) => {
    after();
    if (calm) { sheet.close(); return; }
    const from = sheet.getBoundingClientRect();
    const to = trigger.getBoundingClientRect();
    sheet.animate([{ transform: "none", opacity: 1 }, { transform: `translate(${to.left + to.width / 2 - (from.left + from.width / 2)}px, ${to.top + to.height / 2 - (from.top + from.height / 2)}px) scale(${Math.max(0.08, to.width / from.width)}) rotate(${turn}deg)`, opacity: 0.4 }], { duration: 320, easing: "ease-in" }).finished.then(() => sheet.close());
  };
  const paper = card.querySelector("[data-paper]");
  const paperSheet = card.querySelector("[data-paper-sheet]");
  const dates = card.querySelector("[data-dates-open]");
  const datesSheet = card.querySelector("[data-dates-sheet]");
  const short = (value) => value ? new Date(`${value}T12:00`).toLocaleDateString("en-US", { month: "short", day: "numeric" }) : "";
  const fillPaper = () => {
    const text = paperSheet.querySelector("textarea").value.trim();
    paper.querySelector("[data-paper-text]").textContent = text || paper.getAttribute("aria-label").replace("Write", "Tap to write");
  };
  const fillDates = () => {
    const arrive = short(datesSheet.querySelector("[name=arrival]").value);
    const leave = short(datesSheet.querySelector("[name=departure]").value);
    dates.querySelector("[data-dates-text]").textContent = arrive || leave ? `${arrive} – ${leave}`.trim() : "Add dates";
  };
  const spot = card.querySelector("[data-spot-open]");
  const spotSheet = card.querySelector("[data-spot-sheet]");
  const pick = (zone) => {
    const value = zone.trim();
    if (!value) return;
    const field = spotSheet.querySelector("[data-spot-value]");
    const before = field.value;
    field.value = value;
    spotSheet.querySelectorAll("[data-spot-choice]").forEach((choice) => choice.setAttribute("aria-pressed", String(choice.dataset.spotChoice === value)));
    close(spotSheet, spot, 0, () => { spot.querySelector("[data-spot-text]").textContent = value; });
    if (!calm) spot.animate([{ transform: "scale(1)" }, { transform: "scale(1.25) rotate(-4deg)", offset: 0.4 }, { transform: "scale(1)" }], { duration: 480, delay: 320, easing: "ease-out" });
    const body = new FormData();
    body.append("dog_id", card.dataset.dog);
    body.append("zone", value);
    fetch("/board/zone", { method: "POST", body, headers: { accept: "application/json" } })
      .then((response) => { if (!response.ok || !(response.headers.get("content-type") || "").includes("json")) throw new Error(); })
      .catch(() => {
        field.value = before;
        spot.querySelector("[data-spot-text]").textContent = before || "No spot yet";
        boardToast("The spot didn't save. Check the connection and try again.");
      });
  };
  const photo = card.querySelector("[data-photo-open]");
  const photoSheet = card.querySelector("[data-photo-sheet]");
  photo.addEventListener("click", () => open(photoSheet, photo, 0));
  photoSheet.querySelector("[data-sheet-done]").addEventListener("click", () => close(photoSheet, photo, 0, () => {}));
  photoSheet.addEventListener("click", (event) => { if (event.target === photoSheet) photoSheet.close(); });
  photoSheet.querySelectorAll("[data-photo-choice]").forEach((choice) => choice.addEventListener("click", () => {
    const width = Number(choice.dataset.w) || 1;
    const height = Number(choice.dataset.h) || 1;
    const shown = photo.querySelector("[data-photo-shown]");
    const before = shown.outerHTML;
    const image = Object.assign(document.createElement("img"), { className: "fridge-photo", src: choice.querySelector("img").src, alt: "" });
    image.dataset.photoShown = "";
    photoSheet.querySelectorAll("[data-photo-choice]").forEach((item) => item.setAttribute("aria-pressed", String(item === choice)));
    close(photoSheet, photo, 0, () => shown.replaceWith(image));
    if (!calm) image.animate([{ transform: "scale(0.6) rotate(-8deg)", opacity: 0.4 }, { transform: "scale(1.08) rotate(2deg)", offset: 0.7 }, { transform: "none", opacity: 1 }], { duration: 520, delay: 300, easing: "ease-out", fill: "backwards" });
    const body = new FormData();
    body.append("photo_id", choice.dataset.photoChoice);
    body.append("left", String(width > height ? (1 - height / width) / 2 : 0));
    body.append("top", String(height > width ? (1 - width / height) / 2 : 0));
    body.append("size", "1");
    fetch(`/dogs/${card.dataset.dog}/cover`, { method: "POST", body })
      .then((response) => { if (!response.ok) throw new Error(); })
      .catch(() => {
        photo.querySelector("[data-photo-shown]").outerHTML = before;
        boardToast("The photo didn't save. Check the connection and try again.");
      });
  }));
  spot.addEventListener("click", () => open(spotSheet, spot, 0));
  spotSheet.querySelectorAll("[data-spot-choice]").forEach((choice) => choice.addEventListener("click", () => pick(choice.dataset.spotChoice)));
  spotSheet.querySelector("[data-spot-add]").addEventListener("click", () => pick(spotSheet.querySelector("[data-spot-new]").value));
  spotSheet.querySelector("[data-spot-new]").addEventListener("keydown", (event) => { if (event.key === "Enter") { event.preventDefault(); pick(event.target.value); } });
  spotSheet.querySelector("[data-sheet-done]").addEventListener("click", () => close(spotSheet, spot, 0, () => {}));
  spotSheet.addEventListener("click", (event) => { if (event.target === spotSheet) spotSheet.close(); });
  paper.addEventListener("click", () => open(paperSheet, paper, -2));
  dates.addEventListener("click", () => open(datesSheet, dates, -90));
  paperSheet.querySelector("[data-sheet-done]").addEventListener("click", () => close(paperSheet, paper, -2, fillPaper));
  datesSheet.querySelector("[data-sheet-done]").addEventListener("click", () => close(datesSheet, dates, -90, fillDates));
  paperSheet.addEventListener("close", fillPaper);
  datesSheet.addEventListener("close", fillDates);
  [paperSheet, datesSheet].forEach((sheet) => sheet.addEventListener("click", (event) => { if (event.target === sheet) sheet.querySelector("[data-sheet-done]").click(); }));
});

document.querySelectorAll("dialog[data-kcs]").forEach((sheet) => {
  const dog = sheet.dataset.kcs;
  const meal = sheet.dataset.meal;
  const calm = matchMedia("(prefers-reduced-motion: reduce)").matches;
  let state = null;
  let dirty = false;
  const load = async () => {
    if (state) return state;
    const response = await fetch(`/dogs/${dog}/card`, { headers: { accept: "application/json" } });
    if (!response.ok) throw new Error();
    state = await response.json();
    return state;
  };
  const appear = (element) => {
    element.hidden = false;
    if (!calm) element.animate([{ opacity: 0, transform: "translateY(-10px) scale(0.98)" }, { opacity: 1, transform: "none" }], { duration: 220, easing: "cubic-bezier(0.2, 0.9, 0.3, 1)" });
  };
  const panels = [...sheet.querySelectorAll("[data-kcs-panel]")];
  const paper = sheet.querySelector("[data-kcs-paper]");
  const closePanels = () => {
    panels.forEach((panel) => { panel.hidden = true; });
    if (paper) paper.hidden = false;
  };
  const make = (tag, className, text) => Object.assign(document.createElement(tag), className ? { className } : {}, text ? { textContent: text } : {});
  const apply = (next) => {
    state = next;
    dirty = true;
    sheet.querySelector("[data-kcs-dates]").textContent = next.dates;
    sheet.querySelector("[data-kcs-zone]").textContent = next.zone || "No spot yet";
    const tabs = sheet.querySelector("[data-kcs-tabs]");
    tabs.querySelectorAll("[data-kcs-flag]").forEach((tab) => tab.remove());
    const add = tabs.querySelector("[data-kcs-add]");
    next.flags.forEach((flag) => {
      const tab = make("button", `flag flag-${flag} fridge-tab`);
      tab.type = "button";
      tab.dataset.kcsFlag = flag;
      tab.setAttribute("aria-label", `What the ${flag} tab means`);
      add.before(tab);
    });
    const list = paper.querySelector(".kcs-lines") || make("ul", "kcs-lines");
    list.replaceChildren(...next.lines[meal].map((item) => {
      const line = make("li", `feed-${item.kind}`);
      if (item.spot) { line.append(make("span", "kcs-at", item.spot), " "); }
      line.append(`${item.amount} ${item.what}`.trim());
      if (item.kind === "medicine") line.append(" ", make("span", "kc-tag kc-tag-med", "Medicine"));
      if (item.note) line.append(make("span", "kcs-small", item.note));
      if (item.unsure) line.append(make("span", "kcs-unsure", `Check with Lisa: ${item.unsure}`));
      return line;
    }));
    paper.querySelectorAll(":scope > .kcs-small").forEach((note) => { if (!note.closest(".kcs-lines")) note.remove(); });
    if (!list.parentElement) paper.querySelector(".kcs-paper-title").after(list);
    if (!next.lines[meal].length) list.replaceChildren(make("li", "kcs-small", `Nothing this ${meal === "am" ? "morning" : "evening"}.`));
  };
  const save = async (fields) => {
    const body = new FormData();
    Object.entries(fields).forEach(([key, value]) => [].concat(value).forEach((item) => body.append(key, item)));
    const response = await fetch(`/dogs/${dog}/card`, { method: "POST", body, headers: { accept: "application/json" } }).catch(() => null);
    if (!response || !response.ok) { boardToast("That didn't save. Check the connection and try again."); return false; }
    apply(await response.json());
    return true;
  };
  const open = async (name) => {
    closePanels();
    const panel = sheet.querySelector(`[data-kcs-panel="${name}"]`);
    try { await load(); } catch { boardToast("Couldn't load the card. Check the connection."); return; }
    if (name === "dates") ["arrival", "departure", "arrival_time", "departure_time"].forEach((key) => { panel.querySelector(`[name=${key}]`).value = state[key]; });
    if (name === "paper") {
      panel.querySelector("[name=instructions]").value = state.instructions;
      panel.querySelector("[name=feed_note]").value = state.feed_note;
      panel.querySelector("[name=eats_last]").checked = state.eats_last;
      paper.hidden = true;
    }
    if (name === "spot") {
      const spots = panel.querySelector("[data-kcs-spots]");
      spots.replaceChildren(...state.zones.map((zone) => {
        const choice = make("button", "fridge-spot-choice", zone);
        choice.type = "button";
        choice.setAttribute("aria-pressed", String(zone === state.zone));
        choice.addEventListener("click", async () => { if (await save({ zone })) closePanels(); });
        return choice;
      }));
    }
    if (name === "photo") {
      const grid = panel.querySelector("[data-kcs-photos]");
      panel.querySelector("[data-kcs-no-photos]").hidden = state.photos.length > 0;
      grid.replaceChildren(...state.photos.map((photo) => {
        const choice = make("button", "fridge-photo-choice");
        choice.type = "button";
        choice.setAttribute("aria-pressed", String(photo.id === state.cover));
        const image = make("img");
        image.src = photo.thumb;
        image.alt = "";
        image.loading = "lazy";
        choice.append(image);
        choice.addEventListener("click", async () => {
          const body = new FormData();
          body.append("photo_id", photo.id);
          body.append("left", String(photo.w > photo.h ? (1 - photo.h / photo.w) / 2 : 0));
          body.append("top", String(photo.h > photo.w ? (1 - photo.w / photo.h) / 2 : 0));
          body.append("size", "1");
          const response = await fetch(`/dogs/${dog}/cover`, { method: "POST", body }).catch(() => null);
          if (!response || !response.ok) { boardToast("The photo didn't save. Check the connection and try again."); return; }
          const shown = sheet.querySelector("[data-kcs-photo]");
          const fresh = make("img", "fridge-photo");
          fresh.src = photo.thumb;
          fresh.alt = "";
          fresh.dataset.kcsPhoto = "";
          shown.replaceWith(fresh);
          if (!calm) fresh.animate([{ transform: "scale(0.6) rotate(-8deg)", opacity: 0.4 }, { transform: "scale(1.08)", offset: 0.7 }, { transform: "none", opacity: 1 }], { duration: 480, easing: "ease-out" });
          state.cover = photo.id;
          dirty = true;
          closePanels();
        });
        return choice;
      }));
    }
    appear(panel);
    panel.querySelector("textarea, input")?.focus({ preventScroll: true });
    panel.scrollIntoView({ block: "nearest", behavior: calm ? "auto" : "smooth" });
  };
  sheet.querySelectorAll("[data-kcs-open]").forEach((button) => button.addEventListener("click", () => open(button.dataset.kcsOpen)));
  sheet.querySelectorAll("[data-kcs-cancel]").forEach((button) => button.addEventListener("click", closePanels));
  sheet.querySelectorAll("[data-kcs-save]").forEach((button) => button.addEventListener("click", async () => {
    const kind = button.dataset.kcsSave;
    const panel = button.closest("[data-kcs-panel]");
    const fields = kind === "dates" ? Object.fromEntries(["arrival", "departure", "arrival_time", "departure_time"].map((key) => [key, panel.querySelector(`[name=${key}]`).value]))
      : kind === "spot" ? { zone: panel.querySelector("[data-kcs-new-spot]").value.trim() }
      : { instructions: panel.querySelector("[name=instructions]").value, feed_note: panel.querySelector("[name=feed_note]").value, eats_last: panel.querySelector("[name=eats_last]").checked ? "1" : "0" };
    if (kind === "spot" && !fields.zone) return;
    button.disabled = true;
    const done = await save(fields);
    button.disabled = false;
    if (done) {
      closePanels();
      if (kind === "paper" && !calm) paper.animate([{ transform: "rotate(-0.6deg) translateY(-14px) scale(1.02)", opacity: 0.6 }, { transform: "rotate(-0.6deg)", opacity: 1 }], { duration: 320, easing: "cubic-bezier(0.34, 1.3, 0.64, 1)" });
    }
  }));
  const tabs = sheet.querySelector("[data-kcs-tabs]");
  const palette = sheet.querySelector("[data-kcs-palette]");
  const add = sheet.querySelector("[data-kcs-add]");
  const setFlags = async (flags) => save({ flags, flags_set: "1" });
  if (tabs && palette && add) {
    add.addEventListener("click", async () => {
      if (!palette.hidden) { palette.hidden = true; add.setAttribute("aria-expanded", "false"); return; }
      try { await load(); } catch { return; }
      palette.querySelectorAll("[data-kcs-pick]").forEach((pick) => { pick.hidden = state.flags.includes(pick.dataset.kcsPick); });
      palette.hidden = false;
      add.setAttribute("aria-expanded", "true");
      if (!calm) [...palette.querySelectorAll("[data-kcs-pick]:not([hidden])")].forEach((pick, index) => pick.animate([{ opacity: 0, transform: "translateY(16px) rotate(-6deg)" }, { opacity: 1, transform: "none" }], { duration: 260, delay: index * 40, easing: "cubic-bezier(0.34, 1.4, 0.64, 1)", fill: "backwards" }));
    });
    palette.addEventListener("click", async (event) => {
      const pick = event.target.closest("[data-kcs-pick]");
      if (!pick) return;
      const from = pick.getBoundingClientRect();
      if (!calm) await palette.animate([{ opacity: 1, transform: "none" }, { opacity: 0, transform: "translateY(-6px)" }], { duration: 140, easing: "ease-in" }).finished;
      palette.hidden = true;
      if (!(await setFlags([...state.flags, pick.dataset.kcsPick]))) return;
      const landed = tabs.querySelector(`[data-kcs-flag="${pick.dataset.kcsPick}"]`);
      if (landed && !calm) { const to = landed.getBoundingClientRect(); landed.animate([{ transform: `translate(${from.left - to.left}px, ${from.top - to.top}px) rotate(-10deg) scale(1.1)` }, { transform: "translateY(-8px)", offset: 0.75 }, { transform: "none" }], { duration: 480, easing: "cubic-bezier(0.34, 1.3, 0.64, 1)" }); }
      palette.hidden = true;
      add.setAttribute("aria-expanded", "false");
    });
  }
  const info = sheet.querySelector("[data-kcs-tabinfo]");
  if (tabs && info) {
    let meanings = JSON.parse(tabs.dataset.meanings || "{}");
    let notes = JSON.parse(tabs.dataset.notes || "{}");
    let open = "";
    const field = (name) => info.querySelector(`[data-tabinfo-${name}]`);
    const show = (flag, auto) => {
      open = flag;
      const swatch = field("swatch");
      swatch.className = `kcs-tabinfo-swatch flag flag-${flag}`;
      field("name").textContent = `${flag[0].toUpperCase()}${flag.slice(1)} tab`;
      field("meaning").textContent = meanings[flag] || "No meaning set yet for this color.";
      field("meaning").classList.toggle("is-empty", !meanings[flag]);
      const read = field("note-read");
      read.textContent = notes[flag] ? `On this card: ${notes[flag]}` : "";
      read.hidden = !notes[flag] || Boolean(field("note-input"));
      if (field("note-input")) {
        field("meaning-input").value = meanings[flag] || "";
        field("meaning-field").hidden = flag === "blue";
        field("note-input").value = notes[flag] || "";
        field("off").hidden = Boolean(auto);
      }
      info.hidden = false;
      if (palette) { palette.hidden = true; add?.setAttribute("aria-expanded", "false"); }
      tabs.querySelectorAll("[data-kcs-flag]").forEach((tab) => tab.classList.toggle("is-open", tab.dataset.kcsFlag === flag));
      if (!calm) info.animate([{ opacity: 0, transform: "translateY(-8px) scale(0.98)" }, { opacity: 1, transform: "none" }], { duration: 200, easing: "cubic-bezier(0.34, 1.3, 0.64, 1)" });
    };
    const hide = () => { info.hidden = true; open = ""; tabs.querySelectorAll(".is-open").forEach((tab) => tab.classList.remove("is-open")); };
    tabs.addEventListener("click", (event) => {
      const tab = event.target.closest("[data-kcs-flag]");
      if (!tab) return;
      if (open === tab.dataset.kcsFlag) { hide(); return; }
      show(tab.dataset.kcsFlag, "auto" in tab.dataset);
    });
    field("close").addEventListener("click", hide);
    field("save")?.addEventListener("click", async (event) => {
      const button = event.currentTarget;
      const flag = open;
      button.disabled = true;
      try {
        const meaning = field("meaning-input").value.trim();
        if (flag !== "blue" && meaning !== (meanings[flag] || "")) {
          const response = await fetch("/board/flag-meaning", { method: "POST", body: new URLSearchParams({ flag, meaning }), headers: { accept: "application/json" } });
          if (!response.ok) throw new Error();
          meanings = await response.json();
          dirty = true;
        }
        const note = field("note-input").value.trim();
        if (note !== (notes[flag] || "")) {
          if (!(await save({ note_flag: flag, flag_note: note }))) return;
          notes = state.flag_notes || {};
        }
        show(flag);
      } catch {
        boardToast("That didn't save. Check the connection and try again.");
      } finally {
        button.disabled = false;
      }
    });
    field("off")?.addEventListener("click", async () => {
      const tab = tabs.querySelector(`[data-kcs-flag="${open}"]`);
      try { await load(); } catch { return; }
      hide();
      if (tab && !calm) await tab.animate([{ transform: "none", opacity: 1 }, { transform: "translateY(-30px) rotate(12deg)", opacity: 0 }], { duration: 220, easing: "ease-in" }).finished;
      if (!(await setFlags(state.flags.filter((flag) => flag !== tab?.dataset.kcsFlag))) && tab) tab.style.opacity = "";
      palette?.querySelectorAll("[data-kcs-pick]").forEach((pick) => { pick.hidden = state.flags.includes(pick.dataset.kcsPick); });
    });
    sheet.addEventListener("close", hide);
  }
  sheet.addEventListener("close", () => {
    closePanels();
    if (palette) palette.hidden = true;
    if (dirty) { sessionStorage.setItem("board-scroll", String(window.scrollY)); location.reload(); }
  });
});

document.querySelectorAll("form[data-out-form][data-out-early]").forEach((form) => {
  const detail = form.querySelector("[name=detail]");
  form.addEventListener("change", () => {
    detail.required = form.querySelector("[name=reason]:checked")?.value === "Something else";
    detail.placeholder = detail.required ? "Tell the team what happened" : "Owner picked up early, wrong date on the card…";
  });
});

document.querySelectorAll("dialog[data-unseen]").forEach((sheet) => {
  sheet.addEventListener("close", () => {
    const ids = sheet.dataset.unseen.split(",").map(Number).filter(Boolean);
    if (!ids.length) return;
    delete sheet.dataset.unseen;
    fetch("/board/pending/seen", { method: "POST", keepalive: true, headers: { "content-type": "application/json", accept: "application/json" }, body: JSON.stringify({ ids }) }).catch(() => {});
    sheet.querySelectorAll(".kcs-changed").forEach((part) => part.classList.remove("kcs-changed"));
    document.querySelectorAll("[data-changes]").forEach((item) => {
      if (item.dataset.changes.split(",").map(Number).some((id) => ids.includes(id))) item.classList.remove("is-changed");
    });
  });
});

document.querySelectorAll("[data-shoot]").forEach((round) => {
  const url = `/rounds/${round.dataset.shoot}`;
  const limit = Number(round.dataset.limit);
  const photos = [...round.querySelectorAll("[data-face]")];
  const all = round.querySelector('[data-pile="all"]');
  const piles = round.querySelector("[data-shoot-piles]");
  const steps = { dogs: round.querySelector('[data-shoot-step="dogs"]'), samples: round.querySelector('[data-shoot-step="samples"]') };
  const chips = round.querySelector("[data-shoot-chips]");
  const note = round.querySelector("[data-shoot-note]");
  const message = round.querySelector("[data-shoot-message]");
  const sort = round.querySelector("[data-shoot-sort]");
  const save = round.querySelector("[data-shoot-save]");
  const again = round.querySelector("[data-shoot-again]");
  const move = round.querySelector("[data-shoot-move]");
  const done = document.querySelector("[data-shoot-done]");
  const samples = new Map();
  let dogs = [];
  let current = null;
  let answers = null;
  let moving = null;
  const count = (number) => `${number} photo${number === 1 ? "" : "s"}`;
  const label = (photo, text) => {
    const tag = photo.querySelector("[data-label]");
    tag.textContent = text;
    tag.hidden = !text;
  };
  const choose = () => {
    dogs = [...round.querySelectorAll("[data-shoot-dog]:checked")].map((input) => ({ id: input.value, name: input.dataset.shootDog }));
    [...samples.keys()].filter((id) => !dogs.some((dog) => dog.id === id)).forEach((id) => samples.delete(id));
    if (!dogs.some((dog) => dog.id === current?.id) || samples.has(current.id)) current = dogs.find((dog) => !samples.has(dog.id)) || null;
    const several = dogs.length > 1;
    note.textContent = dogs.length > limit ? `With more than ${limit} dogs the app makes more mistakes. Check the result with care.` : "";
    steps.samples.hidden = all.hidden = !several;
    chips.replaceChildren(...dogs.map((dog) => {
      const chip = document.createElement("button");
      chip.type = "button";
      chip.className = "shoot-chip";
      chip.classList.toggle("is-ready", samples.has(dog.id));
      chip.setAttribute("aria-pressed", String(dog.id === current?.id));
      chip.textContent = samples.has(dog.id) ? `${dog.name} ✓` : dog.name;
      chip.addEventListener("click", () => { samples.delete(dog.id); current = dog; choose(); });
      return chip;
    }));
    photos.forEach((photo) => label(photo, dogs.find((dog) => several && samples.get(dog.id) === photo.dataset.face)?.name || ""));
    sort.disabled = !dogs.length || (several && samples.size < dogs.length);
    sort.textContent = dogs.length ? `Sort this round: ${dogs.map((dog) => dog.name).join(", ")}` : "Sort this round";
    message.textContent = several ? (current ? `Tap a clear photo of ${current.name}.` : "Ready. Tap a name to change its photo.") : "";
  };
  const show = () => {
    const groups = [{ id: "", title: "Not sure", text: "Tap a photo to say which dog it is, or leave it for later." }, ...dogs.map((dog, index) => ({ id: dog.id, title: dog.name, text: index ? "" : "Tap a photo if it's in the wrong place." }))];
    piles.querySelectorAll('[data-pile]:not([data-pile="all"])').forEach((pile) => pile.remove());
    groups.forEach((group) => {
      const mine = photos.filter((photo) => answers.get(photo.dataset.face).dog === group.id);
      if (!mine.length) return;
      const pile = document.createElement("section");
      pile.className = "shoot-pile";
      pile.dataset.pile = group.id || "unsure";
      const title = document.createElement("h2");
      title.textContent = `${group.title} `;
      const total = document.createElement("span");
      total.className = "muted";
      total.textContent = `(${mine.length})`;
      title.append(total);
      const list = document.createElement("ul");
      list.className = "pick-photos";
      mine.forEach((photo) => {
        const item = document.createElement("li");
        item.append(photo);
        list.append(item);
        label(photo, answers.get(photo.dataset.face).why);
      });
      pile.append(title);
      if (group.text) {
        const text = document.createElement("p");
        text.className = "muted small-text";
        text.textContent = group.text;
        pile.append(text);
      }
      pile.append(list);
      piles.append(pile);
    });
    const ready = [...answers.values()].filter((answer) => answer.dog).length;
    save.textContent = `Save ${count(ready)}`;
    save.disabled = !ready;
    message.textContent = ready < photos.length ? `${count(photos.length - ready)} ${photos.length - ready === 1 ? "stays" : "stay"} for later.` : "";
  };
  const back = () => {
    answers = null;
    const list = all.querySelector("[data-pile-photos]");
    photos.forEach((photo) => { const item = document.createElement("li"); item.append(photo); list.append(item); });
    piles.querySelectorAll('[data-pile]:not([data-pile="all"])').forEach((pile) => pile.remove());
    list.querySelectorAll("li:empty").forEach((item) => item.remove());
    steps.dogs.hidden = sort.hidden = false;
    save.hidden = again.hidden = true;
    choose();
  };
  round.querySelectorAll("[data-shoot-dog]").forEach((input) => input.addEventListener("change", choose));
  photos.forEach((photo) => photo.addEventListener("click", () => {
    if (answers) {
      moving = photo;
      move.querySelector("[data-move-photo]").src = photo.dataset.web;
      move.querySelector("[data-move-dogs]").replaceChildren(...dogs.map((dog) => {
        const button = document.createElement("button");
        button.type = "button";
        button.className = "button";
        button.dataset.move = dog.id;
        button.textContent = dog.name;
        return button;
      }));
      move.showModal();
      return;
    }
    if (!current) return;
    [...samples].filter(([, face]) => face === photo.dataset.face).forEach(([id]) => samples.delete(id));
    samples.set(current.id, photo.dataset.face);
    choose();
  }));
  move.addEventListener("click", (event) => {
    const button = event.target.closest("[data-move], [data-move-cancel]");
    if (!button) return;
    if ("move" in button.dataset) {
      answers.set(moving.dataset.face, { dog: button.dataset.move, why: "" });
      show();
    }
    move.close();
  });
  sort.addEventListener("click", async () => {
    const body = new FormData();
    dogs.forEach((dog) => body.append("dogs", dog.id));
    if (dogs.length > 1) samples.forEach((face, dog) => body.append("samples", `${face}:${dog}`));
    sort.disabled = true;
    message.textContent = "Sorting…";
    const response = await fetch(`${url}/sort`, { method: "POST", body }).catch(() => null);
    sort.disabled = false;
    if (!response || !response.ok) {
      message.textContent = "The round didn't sort. Please try again.";
      return;
    }
    const found = new Map((await response.json()).answers.map((answer) => [String(answer.face), { dog: answer.dog ? String(answer.dog) : "", why: answer.why }]));
    answers = new Map(photos.map((photo) => [photo.dataset.face, found.get(photo.dataset.face) || { dog: "", why: "Someone already sorted it" }]));
    steps.dogs.hidden = steps.samples.hidden = all.hidden = sort.hidden = true;
    save.hidden = again.hidden = false;
    show();
    window.scrollTo({ top: 0 });
  });
  again.addEventListener("click", back);
  save.addEventListener("click", async () => {
    const body = new FormData();
    answers.forEach((answer, face) => { if (answer.dog) body.append("answers", `${face}:${answer.dog}`); });
    save.disabled = true;
    const response = await fetch(url, { method: "POST", body }).catch(() => null);
    if (!response || !response.ok) {
      save.disabled = false;
      message.textContent = "It didn't save. Please try again.";
      return;
    }
    const result = await response.json();
    round.hidden = true;
    done.hidden = false;
    done.querySelector("[data-done-title]").textContent = `Saved ${count(result.done)}`;
    done.querySelector("[data-done-note]").textContent = result.done < photos.length ? `${count(photos.length - result.done)} left in this round for later.` : "This round is done.";
    const undo = done.querySelector("[data-shoot-undo]");
    undo.hidden = !result.undo;
    undo.addEventListener("click", async () => {
      undo.disabled = true;
      const step = new FormData();
      step.append("token", result.undo);
      const answer = await fetch("/undo", { method: "POST", body: step }).catch(() => null);
      if (answer?.ok) { location.reload(); return; }
      undo.disabled = false;
      done.querySelector("[data-done-note]").textContent = "It couldn't be undone here. You can do it from History.";
    });
    window.scrollTo({ top: 0 });
  });
  choose();
});

document.querySelectorAll(".moves-lane").forEach((lane) => {
  const waiting = lane.querySelector("[data-mv-waiting]");
  const finished = lane.querySelector("[data-mv-finished]");
  if (!waiting || !finished) return;
  const done = finished.querySelector("[data-mv-done]");
  const more = finished.querySelector("[data-mv-more]");
  const calm = matchMedia("(prefers-reduced-motion: reduce)").matches;
  const fold = () => {
    const items = [...done.children];
    const open = more.getAttribute("aria-expanded") === "true";
    items.forEach((item, index) => item.classList.toggle("mv-more", index >= 2 && !open));
    more.hidden = items.length <= 2;
    more.textContent = open ? "Show less" : `Show ${items.length - 2} more`;
    finished.hidden = items.length === 0;
    const empty = lane.querySelector(".mv-all-done");
    if (empty) empty.hidden = waiting.children.length > 0;
  };
  more.addEventListener("click", () => {
    more.setAttribute("aria-expanded", String(more.getAttribute("aria-expanded") !== "true"));
    fold();
    if (!calm && more.getAttribute("aria-expanded") === "true") done.querySelectorAll(".mv").forEach((item, index) => { if (index >= 2) item.animate([{ opacity: 0, transform: "translateY(-8px)" }, { opacity: 1, transform: "none" }], { duration: 220, delay: (index - 2) * 30, easing: "ease-out", fill: "backwards" }); });
  });
  lane.addEventListener("submit", (event) => {
    const form = event.target.closest(".mv-quick");
    if (!form) return;
    event.preventDefault();
    const card = form.closest(".mv");
    const kind = card.dataset.mvKind;
    const cards = [...lane.querySelectorAll(".mv")];
    const before = new Map(cards.map((item) => [item, item.getBoundingClientRect()]));
    const from = { list: card.parentElement, next: card.nextElementSibling };
    form.hidden = true;
    card.classList.add("mv-done");
    const text = card.querySelector(".mv-text");
    const state = Object.assign(document.createElement("span"), { className: "mv-state" });
    state.innerHTML = '<svg class="icon" aria-hidden="true"><use href="#i-check"/></svg>';
    state.append(kind === "arrives" ? "Here now" : "Gone home now");
    text.append(state);
    finished.hidden = false;
    done.prepend(card);
    fold();
    if (!calm) [...lane.querySelectorAll(".mv")].forEach((item) => {
      const was = before.get(item);
      if (!was || item.classList.contains("mv-more")) return;
      const now = item.getBoundingClientRect();
      const lift = item === card;
      item.animate(lift ? [{ transform: `translate(${was.left - now.left}px, ${was.top - now.top}px) scale(1.03)` }, { transform: "scale(1.03)", offset: 0.7 }, { transform: "none" }] : [{ transform: `translate(${was.left - now.left}px, ${was.top - now.top}px)` }, { transform: "none" }], { duration: lift ? 520 : 380, easing: "cubic-bezier(0.34, 1.25, 0.64, 1)" });
    });
    fetch(form.action, { method: "POST", body: new FormData(form), headers: { accept: "application/json" } })
      .then((response) => { if (!response.ok || !(response.headers.get("content-type") || "").includes("json")) throw new Error(); })
      .catch(() => {
        state.remove();
        card.classList.remove("mv-done");
        form.hidden = false;
        from.list.insertBefore(card, from.next && from.next.parentElement === from.list ? from.next : null);
        fold();
        boardToast("That didn't save. Check the connection and try again.");
      });
  });
});

document.querySelectorAll("[data-helper]").forEach((sheet) => {
  const form = sheet.querySelector("[data-helper-form]");
  const field = form.elements.words;
  const mic = sheet.querySelector("[data-helper-mic]");
  const examples = sheet.querySelector("[data-helper-examples]");
  const wait = sheet.querySelector("[data-helper-wait]");
  const answer = sheet.querySelector("[data-helper-answer]");
  const Listener = window.SpeechRecognition || window.webkitSpeechRecognition;
  let listener = null;
  let turn = 0;
  let saved = false;
  const make = (tag, className, text = "") => Object.assign(document.createElement(tag), { className, textContent: text });
  const icon = (name) => {
    const holder = document.createElement("span");
    holder.innerHTML = `<svg class="icon" aria-hidden="true"><use href="#${name}"/></svg>`;
    return holder.firstChild;
  };
  const face = (dog) => {
    const photo = dog.thumb ? Object.assign(make("img", "helper-photo"), { src: dog.thumb, alt: "" }) : make("span", "helper-photo");
    if (!dog.thumb) photo.append(icon("i-paw"));
    const words = document.createElement("span");
    words.append(make("strong", "", dog.name), make("small", "", [dog.spot, dog.stay].filter(Boolean).join(" · ")));
    return [photo, words];
  };
  const send = (url, options) => fetch(url, { method: "POST", ...options, headers: { accept: "application/json", ...options.headers } })
    .then((response) => (response.ok && (response.headers.get("content-type") || "").includes("json") ? response.json() : { error: "That didn't go through. Reload the page and try again." }))
    .catch(() => ({ error: "No connection. Check it and try again." }));
  const say = (...parts) => {
    wait.hidden = true;
    answer.hidden = false;
    answer.replaceChildren(...parts);
    answer.scrollIntoView({ block: "nearest" });
  };
  const show = (changes, problems) => {
    const list = make("ul", "helper-list");
    const save = make("button", "primary helper-save");
    const count = () => { save.textContent = list.children.length > 1 ? `Save ${list.children.length} changes` : "Save"; };
    changes.forEach((item) => {
      const row = Object.assign(document.createElement("li"), { helperChange: { change: item.change, before: item.before } });
      if (item.dog) {
        const head = make("div", "helper-dog");
        head.append(...face(item.dog));
        row.append(head);
      }
      row.append(make("p", "helper-what", item.title));
      if (item.before) row.append(make("p", "helper-before", item.before));
      row.append(make("p", "helper-after", item.after));
      item.reads.filter((line) => line !== item.after).forEach((line) => row.append(make("p", "helper-reads", line)));
      if (item.warn) row.append(make("p", "helper-warn", item.warn));
      const off = Object.assign(make("button", "helper-off"), { type: "button" });
      off.setAttribute("aria-label", `Leave out: ${item.dog ? `${item.dog.name}, ` : ""}${item.after}`);
      off.append(icon("i-close"));
      off.addEventListener("click", () => {
        row.remove();
        count();
        if (!list.children.length) { answer.hidden = true; field.focus(); }
      });
      row.append(off);
      list.append(row);
    });
    count();
    save.type = "button";
    save.addEventListener("click", async () => {
      save.disabled = true;
      save.textContent = "Saving…";
      const rows = [...list.children];
      const found = await send("/assistant/save", { headers: { "content-type": "application/json" }, body: JSON.stringify({ changes: rows.map((row) => row.helperChange) }) });
      if (found.error) {
        say(make("p", "helper-say", found.error));
        return;
      }
      saved = true;
      field.value = "";
      say(make("p", "helper-say", found.saved > 1 ? `Saved ${found.saved} changes.` : "Saved."));
    });
    say(...problems.map((problem) => make("p", "helper-warn", problem)), ...(changes.length ? [list, save] : []));
  };
  const ask = async (picked = []) => {
    const words = field.value.trim();
    if (!words) { field.focus(); return; }
    const mine = turn += 1;
    field.blur();
    examples.hidden = true;
    answer.hidden = true;
    wait.hidden = false;
    const body = new URLSearchParams({ words });
    picked.forEach((dog) => body.append("picked", dog));
    const found = await send("/assistant/ask", { body });
    if (mine !== turn) return;
    if (found.error) { say(make("p", "helper-say", found.error)); return; }
    if (found.changes.length || found.problems.length) { show(found.changes, found.problems); return; }
    say(make("p", "helper-say", found.question), ...found.choices.map((dog) => {
      const pick = Object.assign(make("button", "helper-pick"), { type: "button" });
      pick.append(...face(dog));
      pick.addEventListener("click", () => ask([...picked, dog.id]));
      return pick;
    }));
  };
  form.addEventListener("submit", (event) => { event.preventDefault(); listener?.abort(); ask(); });
  field.addEventListener("keydown", (event) => {
    if (event.key === "Enter" && !event.shiftKey && !event.isComposing) { event.preventDefault(); form.requestSubmit(); }
  });
  field.addEventListener("input", () => { turn += 1; wait.hidden = true; answer.hidden = true; });
  examples.querySelectorAll("button").forEach((button) => button.addEventListener("click", () => { field.value = button.textContent; field.focus(); }));
  sheet.addEventListener("close", () => {
    listener?.abort();
    if (!saved) return;
    sessionStorage.setItem("board-scroll", String(window.scrollY));
    location.reload();
  });
  if (!Listener) return;
  mic.hidden = false;
  mic.addEventListener("click", () => {
    if (listener) { listener.stop(); return; }
    let heard = "";
    listener = Object.assign(new Listener(), { lang: navigator.language || "en-CA", interimResults: true });
    const label = (text, on) => { mic.querySelector("span").textContent = text; mic.setAttribute("aria-pressed", String(on)); };
    listener.addEventListener("result", (event) => {
      heard = [...event.results].map((result) => result[0].transcript).join(" ").trim();
      field.value = heard;
    });
    listener.addEventListener("error", (event) => {
      heard = "";
      if (event.error === "not-allowed" || event.error === "service-not-allowed") say(make("p", "helper-say", "The microphone is off for this page. Use the microphone on your keyboard, or type it."));
    });
    listener.addEventListener("end", () => {
      listener = null;
      label("Speak", false);
      if (heard) ask();
    });
    turn += 1;
    answer.hidden = true;
    label("Listening…", true);
    listener.start();
  });
});
