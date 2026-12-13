"""Unit tests for the compose probe agent: the action allowlist, argument checks and the Runtime HTTP contract.

No docker needed: every case here is refused or answered before the agent touches the engine.
"""
import http.client
import importlib.util
import json
import pathlib
import threading
from http.server import ThreadingHTTPServer

import pytest

spec = importlib.util.spec_from_file_location("compose_agent", pathlib.Path(__file__).resolve().parents[1] / "agent" / "agent.py")
agent = importlib.util.module_from_spec(spec)
spec.loader.exec_module(agent)


@pytest.fixture(scope="module")
def server(tmp_path_factory):
    agent.WORK = str(tmp_path_factory.mktemp("work"))
    agent.SOCK = str(pathlib.Path(agent.WORK) / "no-docker.sock")  # never an engine here
    srv = ThreadingHTTPServer(("127.0.0.1", 0), agent.Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield srv.server_address[1]
    srv.shutdown()


def call(port, body: bytes, chunked=False, path="/invocations"):
    c = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    if chunked:
        c.putrequest("POST", path)
        c.putheader("Transfer-Encoding", "chunked")
        c.endheaders()
        c.send(b"%x\r\n%s\r\n0\r\n\r\n" % (len(body), body))
    else:
        c.request("POST", path, body=body, headers={"Content-Type": "application/json"})
    r = c.getresponse()
    return r.status, json.loads(r.read())


def test_ping(server):
    c = http.client.HTTPConnection("127.0.0.1", server, timeout=5)
    c.request("GET", "/ping")
    r = c.getresponse()
    assert r.status == 200 and json.loads(r.read())["status"] == "Healthy"


@pytest.mark.parametrize("payload", [b'{"action": "rm -rf /"}', b'{"action": "sh", "cmd": "id"}', b"[1, 2]", b'"diag"', b"{}"])
def test_unknown_or_malformed_action_is_refused(server, payload):
    code, body = call(server, payload)
    assert code == 400 and body["error"] == "unknown action"
    assert set(body["allowed"]) == set(agent.ACTIONS)


def test_non_json_is_refused(server):
    assert call(server, b"not json")[0] == 400


@pytest.mark.parametrize("svc", ["x; id", "../etc", "", None, "kafka kafka"])
def test_logs_service_must_be_in_allowlist(server, svc):
    code, body = call(server, json.dumps({"action": "logs", "service": svc}).encode())
    assert code == 200 and "must be one of" in body["result"]["error"]


@pytest.mark.parametrize("name", ["build", "x", None, "up; id"])
def test_job_name_must_be_known(server, name):
    _, body = call(server, json.dumps({"action": "job", "job": name}).encode())
    assert body["result"]["error"] == "job must be up, test or down"


@pytest.mark.parametrize("action", ["up", "test", "ps"])
def test_engine_actions_refuse_without_engine(server, action):
    _, body = call(server, json.dumps({"action": action}).encode())
    assert "engine not running" in body["result"]["error"]


def test_chunked_body_is_read(server):
    code, body = call(server, b'{"action": "job", "job": "up"}', chunked=True)
    assert code == 200 and body["result"] == {"state": "none"}


def test_unknown_path_is_404(server):
    assert call(server, b"{}", path="/other")[0] == 404


def test_report_without_results_is_empty(server):
    _, body = call(server, b'{"action": "report"}')
    assert body["result"]["totals"]["tests"] == 0


@pytest.mark.parametrize("payload", [
    {"registry": "evil.example.com", "token": "x"},
    {"registry": "123456789012.dkr.ecr.ap-northeast-2.amazonaws.com.evil.com", "token": "x"},
    {"registry": "123456789012.dkr.ecr.ap-northeast-2.amazonaws.com", "token": ""},
    {"registry": "123456789012.dkr.ecr.ap-northeast-2.amazonaws.com"},
])
def test_registry_login_validates_input(server, payload):
    _, body = call(server, json.dumps({"action": "registry_login", **payload}).encode())
    assert "must be an ECR registry" in body["result"]["error"]


def test_prebuilt_images_must_come_from_logged_in_registry(monkeypatch):
    reg = "123456789012.dkr.ecr.ap-northeast-2.amazonaws.com"
    monkeypatch.setitem(agent.IMAGES, "_registry", reg)
    assert agent.prebuilt_images({"prebuilt": {"emulator": f"{reg}/lab:emu-1"}}) == {"EMU_IMAGE": f"{reg}/lab:emu-1"}
    for bad in ("docker.io/library/redis:7", f"{reg}.evil.com/lab:x", f"{reg}/lab:x; id", f"{reg}/lab"):
        with pytest.raises(ValueError):
            agent.prebuilt_images({"prebuilt": {"runner": bad}})


def test_prebuilt_needs_registry_login(monkeypatch):
    monkeypatch.delitem(agent.IMAGES, "_registry", raising=False)
    with pytest.raises(ValueError, match="registry_login first"):
        agent.prebuilt_images({"prebuilt": {"emulator": "x"}})


def test_metadata_targets_cover_imds_and_execution_role_endpoint():
    names = dict(agent.metadata_targets({"AWS_EC2_METADATA_SERVICE_ENDPOINT": "http://100.88.0.1:36197/"}))
    assert names["instance_imds"] == ["-d", "169.254.169.254/32"]
    assert names["execution_role_endpoint"] == ["-d", "100.88.0.1/32", "-p", "tcp", "--dport", "36197", "-m", "conntrack", "--ctstate", "NEW"]


@pytest.mark.parametrize("endpoint", ["", "http://metadata.local:80/", "http://100.88.0.1/", "http://1.2.3.4:80; id/"])
def test_metadata_targets_ignore_missing_or_odd_endpoint(endpoint):
    assert [n for n, _ in agent.metadata_targets({"AWS_EC2_METADATA_SERVICE_ENDPOINT": endpoint})] == ["instance_imds"]


def test_block_metadata_inserts_each_rule_in_both_chains(monkeypatch):
    calls = []
    monkeypatch.setenv("AWS_EC2_METADATA_SERVICE_ENDPOINT", "http://100.88.0.1:36197/")
    monkeypatch.delenv("LAB_BLOCK_METADATA", raising=False)
    monkeypatch.setattr(agent, "sh", lambda args, timeout=0: calls.append(args) or {"rc": 1 if args[1] == "-C" else 0})
    out = agent.block_metadata()
    inserted = [c for c in calls if c[1] == "-I"]
    assert out["blocked"] and out["execution_role_endpoint_found"] and len(inserted) == 4
    assert {c[2] for c in inserted} == {"OUTPUT", "DOCKER-USER"}
