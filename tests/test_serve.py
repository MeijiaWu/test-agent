"""The model launcher against a stand-in server: no llama.cpp and no GPU needed."""
import json
import socket
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

from conftest import ROOT, script
from testagent import serve
from testagent.config import load
from testagent.schemas import IssueAnalysis

# A "model" is a file holding its answer. The stand-in takes llama-server's flags, needs half
# a second to become ready, and writes down how it was started.
FAKE = r'''
import json, os, sys, time
from http.server import BaseHTTPRequestHandler, HTTPServer
args = sys.argv[1:]
if "--version" in args:
    print("version: stand-in 1", file=sys.stderr)
    sys.exit(0)
port, model = int(args[args.index("--port") + 1]), args[args.index("-m") + 1]
answer = open(model).read()
if answer.startswith("broken"):
    sys.exit("error: failed to load model")
with open(model + ".seen", "w") as seen:
    json.dump({"argv": args, "llama_env": sorted(k for k in os.environ if k.startswith("LLAMA_"))}, seen)
ready = time.time() + 0.5
class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass
    def reply(self, code, body):
        data = json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)
    def do_GET(self):
        self.reply(200 if self.path == "/health" and time.time() >= ready else 503, {"status": "ok"})
    def do_POST(self):
        self.rfile.read(int(self.headers.get("Content-Length", 0)))
        self.reply(200, {"id": "x", "object": "chat.completion", "created": 0, "model": "stand-in",
                         "choices": [{"index": 0, "finish_reason": "stop",
                                      "message": {"role": "assistant", "content": answer}}],
                         "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2}})
HTTPServer(("127.0.0.1", port), Handler).serve_forever()
'''
ANALYSIS = script([])["analyze_issue"][0]
OTHER = json.dumps({"summary": "something else entirely", "requirements": [], "ambiguities": [], "symbols": []})


def free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


@pytest.fixture
def rig(tmp_path):
    """A profile file with two working "models" and a broken one."""
    fake = tmp_path / "fake_server.py"
    fake.write_text(FAKE)
    for name, answer in (("a.gguf", ANALYSIS), ("b.gguf", OTHER), ("broken.gguf", "broken")):
        (tmp_path / name).write_text(answer)
    marks = tmp_path / "hooks.txt"
    config = {"server": [sys.executable, str(fake)], "port": free_port(), "profiles": {
        "a": {"model": str(tmp_path / "a.gguf"), "args": ["-c", 4096], "alias": "qwen",
              "before": f"echo before >> {marks}", "after": f"echo after >> {marks}"},
        "b": {"model": str(tmp_path / "b.gguf")},
        "broken": {"model": str(tmp_path / "broken.gguf"), "after": f"echo after >> {marks}"}}}
    path = tmp_path / "models.yaml"
    path.write_text(yaml.safe_dump(config))
    return path, config, marks


def test_serving_starts_the_profile_reports_it_and_stops_it(rig, tmp_path, monkeypatch):
    path, config, marks = rig
    monkeypatch.setenv("LLAMA_API_KEY", "would make the server demand a key")
    monkeypatch.setenv("LLAMA_ARG_CTX_SIZE", "1")
    monkeypatch.setenv("LLAMA_CACHE", "/where/downloads/live")
    with serve.serving("a", path, tmp_path / "server.log") as info:
        port = config["port"]
        assert info["base_url"] == f"http://127.0.0.1:{port}/v1" and info["alias"] == "qwen"
        assert info["command"][2:] == ["-m", str(tmp_path / "a.gguf"), "--alias", "qwen", "--host", "127.0.0.1",
                                       "--port", str(port), "-c", "4096"]
        assert info["model"]["bytes"] == len(ANALYSIS) and len(info["model"]["fingerprint"]) == 16
        assert info["server_version"] == "version: stand-in 1"
        assert serve._listening(port)                                   # ready: the block may use it
        assert marks.read_text().split() == ["before"]
        json.dumps(info)                                                # goes into the run's config.json
    assert not serve._listening(port) and marks.read_text().split() == ["before", "after"]
    seen = json.loads((tmp_path / "a.gguf.seen").read_text())
    assert seen["llama_env"] == ["LLAMA_CACHE"]     # flags and key stay out: the command is the configuration


def test_the_profile_file_can_name_a_default_and_shared_settings(rig):
    _, config, _ = rig
    shared = {**config, "default": "b", "args": ["-np", 2], "before": "echo shared", "after": "echo done"}
    b = serve.describe(None, shared)
    assert b["profile"] == "b" and b["command"][-2:] == ["-np", "2"] and b["before"] == "echo shared"
    a = serve.describe("a", shared)                   # a profile's own settings win
    assert a["command"][-2:] == ["-c", "4096"] and a["before"].startswith("echo before")
    with pytest.raises(ValueError, match="no 'default:'"):
        serve.describe(None, config)


def test_the_default_model_name_is_the_profile_name_and_files_differ(rig):
    path, config, _ = rig
    a, b = serve.describe("a", config), serve.describe("b", config)
    assert b["alias"] == "b" and a["model"]["fingerprint"] != b["model"]["fingerprint"]
    with pytest.raises(ValueError, match="unknown model profile 'c'"):
        serve.describe("c", config)
    with pytest.raises(ValueError, match="exactly one of"):
        serve.describe("x", {"profiles": {"x": {"model": "a", "hf": "b"}}})
    with pytest.raises(ValueError, match="model file not found"):
        serve.describe("x", {"profiles": {"x": {"model": "/nonexistent/model.gguf"}}})
    assert serve.describe("x", {"profiles": {"x": {"hf": "owner/repo:Q4"}}})["command"][:3] == \
        ["llama-server", "-hf", "owner/repo:Q4"]


def test_a_server_that_fails_to_load_is_reported_with_its_log(rig, tmp_path):
    path, _, marks = rig
    with pytest.raises(RuntimeError, match="exited with code 1\n.*failed to load model"):
        with serve.serving("broken", path, tmp_path / "server.log"):
            pytest.fail("the block must not run")
    assert marks.read_text().split() == ["after"]                      # the GPU owner is restored anyway


def test_a_port_in_use_is_refused_and_nothing_is_stopped(rig, tmp_path):
    path, config, _ = rig
    with socket.socket() as taken:
        taken.bind(("127.0.0.1", config["port"]))
        taken.listen()
        with pytest.raises(RuntimeError, match="already in use"):
            with serve.serving("b", path, tmp_path / "server.log"):
                pytest.fail("the block must not run")
        assert serve._listening(config["port"])                        # the other listener is untouched
    assert not (tmp_path / "b.gguf.seen").exists()


def test_attach_points_the_run_at_the_served_model(rig, tmp_path, monkeypatch):
    path, config, _ = rig
    cleanup = []
    monkeypatch.setattr(serve.atexit, "register", cleanup.append)
    cfg = load(overrides=["llm.cache_dir=null"])
    info = serve.attach(cfg.llm, "b", path, tmp_path / "server.log")
    try:
        assert (cfg.llm.base_url, cfg.llm.model) == (info["base_url"], "b")
        assert serve._listening(config["port"])
    finally:
        cleanup[0]()                                                    # what the interpreter does at exit
    assert not serve._listening(config["port"])


def test_match_model_finds_the_profile_that_reproduces_a_run(rig, tmp_path):
    path, _, _ = rig
    run = tmp_path / "old_run"
    (run / "trajectories").mkdir(parents=True)
    (run / "trajectories" / "toy-1.json").write_text(json.dumps(
        {"analysis": IssueAnalysis.model_validate_json(OTHER).model_dump()}))
    tasks = tmp_path / "tasks.jsonl"
    tasks.write_text(json.dumps({"instance_id": "toy-1", "repo": "local/toy", "problem_statement": "x"}) + "\n")
    done = subprocess.run([sys.executable, str(ROOT / "bench" / "match_model.py"), "--reference", str(run),
                           "--profiles", "a", "b", "broken", "--models", str(path), "--tasks", str(tasks),
                           "--log-dir", str(tmp_path / "logs"), "--set", "llm.max_retries=0"],
                          capture_output=True, text=True, cwd=ROOT)
    assert done.returncode == 0, done.stderr[-2000:]
    lines = done.stdout.splitlines()
    assert lines[0].startswith("a: 0/1 identical") and lines[1] == "b: 1/1 identical, mean similarity 1.000"
    assert lines[2].startswith("broken: failed -- RuntimeError")
    assert lines[3] == "reproduces the reference: b"
    assert json.loads(lines[4])["model"]["path"] == str(Path(tmp_path / "b.gguf"))


def test_the_scan_filter_looks_at_the_whole_path(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT / "bench"))
    import match_model
    wanted = tmp_path / "qwen38-quant" / "work" / "models" / "Q4_K_M.gguf"
    other = tmp_path / "llama3" / "Q4_K_M.gguf"
    for path in (wanted, other):
        path.parent.mkdir(parents=True)
        path.write_text("x")
    assert match_model.model_files([tmp_path], "Qwen", 0) == {"Q4_K_M": wanted.resolve()}
    assert sorted(match_model.model_files([tmp_path], None, 0).values()) == sorted([other.resolve(), wanted.resolve()])
    assert match_model.model_files([tmp_path], None, 2 ** 30) == {}            # too small to be a model


def test_match_model_can_scan_a_folder_for_model_files(rig, tmp_path):
    path, _, marks = rig
    (tmp_path / "mmproj-b.gguf").write_text(OTHER)                     # a projector, not a model
    (tmp_path / "big-00002-of-00003.gguf").write_text(OTHER)           # a later part of a split model
    run = tmp_path / "old_run"
    (run / "trajectories").mkdir(parents=True)
    (run / "trajectories" / "toy-1.json").write_text(json.dumps(
        {"analysis": IssueAnalysis.model_validate_json(OTHER).model_dump()}))
    (run / "config.json").write_text(json.dumps({"config": {"llm": {"model": "qwen"}}}))
    tasks = tmp_path / "tasks.jsonl"
    tasks.write_text(json.dumps({"instance_id": "toy-1", "repo": "local/toy", "problem_statement": "x"}) + "\n")
    done = subprocess.run([sys.executable, str(ROOT / "bench" / "match_model.py"), "--reference", str(run),
                           "--scan", str(tmp_path), "--min-gb", "0", "--models", str(path), "--tasks", str(tasks),
                           "--log-dir", str(tmp_path / "logs"), "--set", "llm.max_retries=0"],
                          capture_output=True, text=True, cwd=ROOT)
    assert done.returncode == 0, done.stderr[-2000:]
    out = done.stdout
    assert out.startswith("3 model file(s) to try:") and "mmproj" not in out and "00002" not in out
    assert "b: 1/1 identical" in out and "broken: failed" in out and "reproduces the reference: b" in out
    assert out.rstrip().endswith(f"default: b\nprofiles:\n  b:\n    model: {tmp_path / 'b.gguf'}\n"
                                 "    alias: qwen    # reuse the cache of old_run")
    assert marks.read_text().split() == ["before", "after"]            # the GPU is freed once, not per model
