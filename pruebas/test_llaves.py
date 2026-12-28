import hashlib
import re

from fastapi.testclient import TestClient

from app.db import AppSetting, SessionLocal
from app.main import app, require_admin

client = TestClient(app, follow_redirects=False)
PHOTOS = ("/api/best-photos", "/api/liked-photos")


def read(key, path):
    return client.get(path, headers={"Authorization": f"Bearer {key}"} if key is not None else {}).status_code


def make(path, **data):
    page = client.post(path, data=data)
    assert page.status_code == 200, page.text[:500]
    found = re.search(r"data-copy=\"(ht_[^\"]+)\"", page.text)
    return found.group(1) if found else "", page.text


def test_llaves():
    assert client.post("/integrations/brands", data={"brand": "Chuva"}).status_code == 303
    assert client.get("/integrations").status_code == 303
    app.dependency_overrides[require_admin] = lambda: None
    assert client.get("/integrations").status_code == 200
    main = "lisa-key"
    with SessionLocal() as db:
        db.add(AppSetting(name="instagot_key_hash", value=hashlib.sha256(main.encode()).hexdigest()))
        db.add(AppSetting(name="instagot_key_at", value="2026-12-23T05:00:00+00:00"))
        db.commit()
    first, page = make("/integrations/brands", brand="  Chuva ", action="make")
    assert first and "Key for Chuva" in page and "Not connected yet" in page
    open("pagina.html", "w").write(page)
    for path in PHOTOS:
        assert [read(first, path), read(main, path), read("tests", path), read("", path), read(None, path), read("other", path)] == [200, 200, 200, 401, 401, 401]
    assert client.post("/api/send-email", json={}, headers={"Authorization": f"Bearer {first}"}).status_code == 401
    assert client.post("/api/decisions", data={"upload_id": 1, "decision": "approve"}, headers={"Authorization": f"Bearer {first}"}).status_code == 401
    assert client.post("/api/send-email", json={}, headers={"Authorization": f"Bearer {main}"}).status_code == 400
    page = client.get("/integrations").text
    assert first not in page and "Last read photos" in page
    assert client.get("/integrations/status").json()["connected"]
    second, _ = make("/integrations/brands", brand="Chuva", action="make")
    other, _ = make("/integrations/brands", brand="x" * 60, action="make")
    assert [read(first, PHOTOS[0]), read(second, PHOTOS[0]), read(other, PHOTOS[0]), read(main, PHOTOS[0])] == [401, 200, 200, 200]
    assert client.post("/integrations/brands", data={"brand": "   "}).status_code in (400, 422)
    make("/integrations/brands", brand="Chuva", action="off")
    assert [read(second, PHOTOS[0]), read(other, PHOTOS[0]), read(main, PHOTOS[0])] == [401, 200, 200]
    replaced, _ = make("/integrations/instagot", action="make")
    assert [read(replaced, PHOTOS[0]), read(main, PHOTOS[0]), read(other, PHOTOS[0])] == [200, 401, 200]
