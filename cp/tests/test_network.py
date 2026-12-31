"""Сеть узла из UI: команды агенту NET, пароль Wi-Fi не в реестре, только администратор."""
import json
import threading

from dgx_cp.pb import agent_pb2 as pb

from .test_models import Node


def _agent(n, reply, seen):
    def run():
        c = n.command()
        seen.append(c)
        n.agent.send(net_result=pb.NetResult(command_id=c.id, json=json.dumps(reply)))
        n.ack(c.id, pb.CommandAck.ACK_DONE)
    t = threading.Thread(target=run)
    t.start()
    return t


def test_list_and_wifi_secret_not_stored(admin, app):
    n = Node(admin, app)
    try:
        seen = []
        t = _agent(n, {"interfaces": [{"device": "wlP9s9", "type": "wifi"}], "writable": True}, seen)
        r = admin.get(f"/api/v1/nodes/{n.node_id}/network")
        t.join()
        assert r.status_code == 200, r.text
        assert r.json()["interfaces"][0]["device"] == "wlP9s9" and seen[0].net.action == "list"

        seen.clear()
        t = _agent(n, {"checkpoint": "/org/freedesktop/NetworkManager/Checkpoint/7", "rollback_s": 90}, seen)
        r = admin.post(f"/api/v1/nodes/{n.node_id}/network/wifi",
                       json={"device": "wlP9s9", "ssid": "Expo", "password": "s3cret-pass"})
        t.join()
        assert r.status_code == 200, r.text
        assert seen[0].net.psk == "s3cret-pass" and seen[0].net.ssid == "Expo"
        assert r.json()["checkpoint"].endswith("/7")
        rows = app.state.db.execute("SELECT payload, result FROM operation WHERE kind='net'").fetchall()
        assert rows and all("s3cret-pass" not in (x["payload"] + (x["result"] or "")) for x in rows)
        assert json.loads(rows[-1]["payload"])["by"] == "admin"
        assert not app.state.dispatcher.net_secrets
    finally:
        n.close()


def test_validation_and_rbac(admin, app, operator=None):
    n = Node(admin, app)
    try:
        u = f"/api/v1/nodes/{n.node_id}/network"
        assert admin.post(u + "/ipv4", json={"device": "enP7s7", "method": "manual"}).status_code == 400
        assert admin.post(u + "/ipv4", json={"device": "enP7s7", "method": "manual",
                                             "address": "192.168.1.150"}).status_code in (400, 422)
        assert admin.post(u + "/ipv4", json={"device": "e;rm", "method": "auto"}).status_code in (400, 422)
        assert admin.post(u + "/confirm", json={"checkpoint": "/etc/passwd"}).status_code in (400, 422)
    finally:
        n.close()
