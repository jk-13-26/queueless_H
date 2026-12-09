import os
import tempfile

import pytest
from fastapi.testclient import TestClient

os.environ["QUEUELESS_DB"] = os.path.join(tempfile.mkdtemp(), "test.db")
import app as queueless  # noqa: E402


@pytest.fixture()
def client():
    if os.path.exists(queueless.DB_PATH):
        os.remove(queueless.DB_PATH)
    with TestClient(queueless.app) as c:
        yield c


def setup_queue(c, counters=1):
    q = c.post("/queues", json={"name": "OPD", "avg_service_minutes": 5}).json()
    cs = [c.post("/counters", json={"queue_id": q["id"], "name": f"C{i}"}).json() for i in range(counters)]
    return q, cs


def test_unique_tokens(client):
    q, _ = setup_queue(client)
    codes = [client.post(f"/queues/{q['id']}/tokens", json={"customer_name": f"P{i}"}).json()["code"] for i in range(3)]
    assert codes == ["Q1-001", "Q1-002", "Q1-003"]


def test_priority_called_first_and_no_double_call(client):
    q, (c,) = setup_queue(client)
    client.post(f"/queues/{q['id']}/tokens", json={"customer_name": "A"})
    urgent = client.post(f"/queues/{q['id']}/tokens", json={"customer_name": "B", "priority": 1}).json()
    called = client.post(f"/counters/{c['id']}/call-next").json()
    assert called["id"] == urgent["id"] and called["status"] == "serving"
    assert client.post(f"/counters/{c['id']}/call-next").status_code == 409


def test_serve_skip_cancel_rules(client):
    q, (c,) = setup_queue(client)
    t = client.post(f"/queues/{q['id']}/tokens", json={"customer_name": "A"}).json()
    assert client.post(f"/tokens/{t['id']}/serve").status_code == 409  # not being served yet
    client.post(f"/counters/{c['id']}/call-next")
    assert client.post(f"/tokens/{t['id']}/serve").json()["status"] == "served"
    assert client.post(f"/tokens/{t['id']}/serve").status_code == 409  # no duplicate processing
    assert client.post(f"/tokens/{t['id']}/cancel").status_code == 409


def test_wait_estimate_updates_with_counters(client):
    q, cs = setup_queue(client, counters=2)
    ts = [client.post(f"/queues/{q['id']}/tokens", json={"customer_name": f"P{i}"}).json() for i in range(3)]
    third = client.get(f"/tokens/{ts[2]['id']}").json()
    assert third["customers_ahead"] == 2 and third["estimated_wait_minutes"] == 2.5  # 2 x 5 / 2 counters
    client.patch(f"/counters/{cs[1]['id']}", json={"status": "closed"})
    assert client.get(f"/tokens/{ts[2]['id']}").json()["estimated_wait_minutes"] == 10.0  # 2 x 5 / 1 counter
    client.post(f"/tokens/{ts[0]['id']}/cancel")
    assert client.get(f"/tokens/{ts[2]['id']}").json()["customers_ahead"] == 1


def test_queue_status(client):
    q, (c,) = setup_queue(client)
    client.post(f"/queues/{q['id']}/tokens", json={"customer_name": "A"})
    client.post(f"/queues/{q['id']}/tokens", json={"customer_name": "B"})
    client.post(f"/counters/{c['id']}/call-next")
    s = client.get(f"/queues/{q['id']}/status").json()
    assert s["counts"]["serving"] == 1 and s["counts"]["waiting"] == 1
    assert s["waiting"][0]["position"] == 1


def test_home_page_and_serving_list(client):
    r = client.get("/")
    assert r.status_code == 200 and "Queueless" in r.text
    q, (c,) = setup_queue(client)
    client.post(f"/queues/{q['id']}/tokens", json={"customer_name": "A"})
    client.post(f"/counters/{c['id']}/call-next")
    s = client.get(f"/queues/{q['id']}/status").json()
    assert s["serving"][0]["id"] == c["id"] or s["serving"][0]["status"] == "serving"
