"""Side-rail tags (sets of categories), the window style, and the emergency fund's staging bucket."""
from fastapi.testclient import TestClient

from app import main
from tests.test_api import H, client, login, make_household  # noqa: F401  (client is a fixture)


def tags(c):
    return c.get("/api/state").json()["category_tags"]


def test_category_tags_crud(client):
    login(client)
    assert tags(client) == []
    r = client.post("/api/category-tags", headers=H, json={"name": "  Upcoming   trip ", "icon": "pouch", "category_ids": [2, 1, 2]})
    assert r.status_code == 200
    tid = r.json()["id"]
    assert tags(client) == [{"id": tid, "name": "Upcoming trip", "icon": "pouch", "sort": 1, "category_ids": [1, 2]}]

    assert client.put(f"/api/category-tags/{tid}", headers=H, json={"name": "Trip", "icon": "letter", "category_ids": [2]}).status_code == 200
    assert tags(client)[0] | {"id": 0} == {"id": 0, "name": "Trip", "icon": "letter", "sort": 1, "category_ids": [2]}

    # A second tag can hold the same category: no money is involved, so overlap is fine.
    t2 = client.post("/api/category-tags", headers=H, json={"name": "Fun stuff", "category_ids": [2]}).json()["id"]
    assert [t["name"] for t in tags(client)] == ["Trip", "Fun stuff"]

    assert client.delete(f"/api/category-tags/{tid}", headers=H).status_code == 200
    assert client.delete(f"/api/category-tags/{tid}", headers=H).status_code == 404   # already gone
    assert client.put(f"/api/category-tags/{tid}", headers=H, json={"name": "X", "category_ids": []}).status_code == 404
    assert [t["id"] for t in tags(client)] == [t2]
    # Deleting a tag leaves categories and money alone.
    st = client.get("/api/state").json()
    assert {c["id"] for c in st["categories"]} == {1, 2}


def test_category_tags_misuse(client):
    login(client)
    post = lambda body: client.post("/api/category-tags", headers=H, json=body)  # noqa: E731
    assert post({"name": "", "category_ids": [1]}).status_code == 400
    assert post({"name": "    ", "category_ids": [1]}).status_code == 400
    assert post({"name": "x" * 41, "category_ids": [1]}).status_code == 422
    assert post({"name": "Bad icon", "icon": "<script>", "category_ids": [1]}).status_code == 422
    assert post({"name": "Ghost", "category_ids": [999]}).status_code == 400          # no such category
    assert post({"name": "Floats", "category_ids": [1.5]}).status_code == 422
    assert post({"name": "Strings", "category_ids": ["1"]}).status_code == 422
    assert post({"name": "Huge", "category_ids": list(range(501))}).status_code == 422
    assert post({"name": "Bills", "category_ids": [1]}).status_code == 200
    r = post({"name": "bILLS", "category_ids": [2]})                                    # same name, any case
    assert r.status_code == 400 and "already a tag" in r.json()["detail"]
    assert post({"name": "<b>Odd</b> 'name' 🙂", "category_ids": [1]}).status_code == 200  # stored as text, shown as text
    assert client.post("/api/category-tags", json={"name": "No CSRF", "category_ids": [1]}).status_code == 403
    for i in range(38):
        assert post({"name": f"T{i}", "category_ids": [1]}).status_code == 200
    r = post({"name": "One too many", "category_ids": [1]})
    assert r.status_code == 400 and "most tags" in r.json()["detail"]
    assert len(tags(client)) == main.MAX_CATEGORY_TAGS


def test_category_tags_stay_in_their_household(client, tmp_path):
    login(client)
    tid = client.post("/api/category-tags", headers=H, json={"name": "Ours", "category_ids": [1]}).json()["id"]
    make_household(tmp_path, "Other house", "kim")
    other = TestClient(main.app)
    assert other.post("/api/login", headers=H, json={"username": "kim", "password": "correct horse battery"}).status_code == 200
    assert other.get("/api/state").json()["category_tags"] == []
    assert other.put(f"/api/category-tags/{tid}", headers=H, json={"name": "Mine", "category_ids": []}).status_code == 404
    assert other.delete(f"/api/category-tags/{tid}", headers=H).status_code == 404
    assert [t["name"] for t in tags(client)] == ["Ours"]


def test_window_style(client):
    login(client)
    assert client.get("/api/state").json()["user"]["style"] == "sleek"
    assert client.patch("/api/account", headers=H, json={"style": "stone"}).status_code == 200
    assert client.get("/api/state").json()["user"]["style"] == "stone"
    assert client.patch("/api/account", headers=H, json={"style": "granite"}).status_code == 422
    assert client.patch("/api/account", headers=H, json={"theme": "paper"}).status_code == 200   # other fields leave it alone
    assert client.get("/api/state").json()["user"]["style"] == "stone"


def test_fund_staging_bucket(client):
    login(client)
    fid = lambda: client.get("/api/state").json()["household"]["fund_category_id"]  # noqa: E731
    assert fid() is None                                     # nothing called "Emergency fund" yet
    conn = main.household_conn(1)
    conn.execute("INSERT INTO categories(id, name, grp, sort) VALUES (3, 'emergency FUND', 'Investing - Long', 3)")
    assert fid() == 3                                        # picked up by name until one is chosen
    assert client.patch("/api/household/fund-category", headers=H, json={"category_id": 1}).status_code == 200
    assert fid() == 1
    assert client.patch("/api/household/fund-category", headers=H, json={"category_id": 0}).status_code == 200
    assert fid() is None                                     # 0 = no staging bucket, even with a matching name
    assert client.patch("/api/household/fund-category", headers=H, json={"category_id": 999}).status_code == 404
    assert client.patch("/api/household/fund-category", headers=H, json={"category_id": -1}).status_code == 422
    assert client.patch("/api/household/fund-category", headers=H, json={"category_id": "1"}).status_code == 422
    conn.execute("UPDATE categories SET archived=1 WHERE id=2")
    assert client.patch("/api/household/fund-category", headers=H, json={"category_id": 2}).status_code == 400
    assert client.patch("/api/household/fund-category", headers=H, json={"category_id": 1}).status_code == 200
    conn.execute("UPDATE categories SET archived=1 WHERE id=1")
    assert fid() is None                                     # a retired staging bucket stops showing
