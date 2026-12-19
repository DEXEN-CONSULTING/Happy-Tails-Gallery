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
    text.textContent = "Link copied";
    setTimeout(() => { text.textContent = label; }, 2000);
  });
});

document.querySelectorAll("form[data-upload]").forEach((form) => {
  const input = form.querySelector("input[type=file]");
  const progress = form.querySelector(".progress");
  if ("open" in form.dataset) form.scrollIntoView({ block: "center" });
  input.addEventListener("change", async () => {
    const files = [...input.files];
    progress.hidden = false;
    let failed = 0;
    for (const [index, file] of files.entries()) {
      progress.textContent = `Uploading ${index + 1} of ${files.length}…`;
      const body = new FormData();
      body.append("files", file);
      const response = await fetch(form.action, { method: "POST", body, headers: { accept: "application/json" } }).catch(() => null);
      if (!response || !response.ok) failed += 1;
    }
    progress.textContent = failed ? `${files.length - failed} uploaded, ${failed} could not be uploaded` : "All photos uploaded";
    setTimeout(() => location.replace(location.pathname), failed ? 2500 : 600);
  });
});

document.querySelectorAll("dialog.viewer").forEach((viewer) => {
  const photos = [...document.querySelectorAll(".photo")];
  const image = viewer.querySelector("img");
  const download = viewer.querySelector("[data-download-link]");
  const age = viewer.querySelector("[data-age-label]");
  const cover = viewer.querySelector("[data-cover-form]");
  const remove = viewer.querySelector("[data-delete-form]");
  let current = 0;
  const show = (index) => {
    current = (index + photos.length) % photos.length;
    const photo = photos[current].dataset;
    image.src = photo.full;
    download.href = photo.download;
    age.textContent = photo.age;
    if (cover) cover.action = `/photos/${photo.id}/cover`;
    if (remove) remove.action = `/photos/${photo.id}/delete`;
  };
  photos.forEach((button, index) => button.addEventListener("click", () => { show(index); viewer.showModal(); }));
  viewer.querySelector("[data-prev]").addEventListener("click", () => show(current - 1));
  viewer.querySelector("[data-next]").addEventListener("click", () => show(current + 1));
  viewer.querySelector("[data-close]").addEventListener("click", () => viewer.close());
  document.addEventListener("keydown", (event) => {
    if (!viewer.open) return;
    if (event.key === "ArrowLeft") show(current - 1);
    if (event.key === "ArrowRight") show(current + 1);
  });
  let startX = null;
  viewer.addEventListener("touchstart", (event) => { startX = event.touches[0].clientX; }, { passive: true });
  viewer.addEventListener("touchend", (event) => {
    const distance = event.changedTouches[0].clientX - startX;
    if (Math.abs(distance) > 50) show(current + (distance < 0 ? 1 : -1));
  });
});

document.querySelectorAll("select[data-autosubmit]").forEach((select) => {
  select.addEventListener("change", () => select.form.submit());
});

const moveBar = document.querySelector("#move-many");
if (moveBar) {
  const picks = [...document.querySelectorAll("[data-pick]")];
  const count = moveBar.querySelector("[data-pick-count]");
  const refresh = () => {
    const chosen = picks.filter((pick) => pick.checked).length;
    moveBar.hidden = chosen === 0;
    count.textContent = `${chosen} selected`;
  };
  picks.forEach((pick) => pick.addEventListener("change", refresh));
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
