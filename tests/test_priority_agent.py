"""Bounded, model-driven ranking. No model server or project imports required."""
import json

import pytest

from testagent.cli import main
from testagent.llm import ScriptedLLM
from testagent.priority import prioritize
from testagent.priority_agent import prioritize_with_agent


@pytest.fixture()
def case(tmp_path):
    base, head = tmp_path / "base", tmp_path / "head"
    base.mkdir()
    head.mkdir()
    (base / "engine.py").write_text("def offset(): return 3\n")
    (head / "engine.py").write_text("def offset(): return 4\n")
    code = "raise RuntimeError('never import this')\nfrom engine import offset\n"
    for i in range(12):
        code += f"def test_case_{i:02}():\n    assert offset() == {i}\n"
    code += "def test_indirect():\n    assert via_fixture() == 3\n"
    for p in (base, head):
        (p / "test_engine.py").write_text(code)
    ids = [f"test_engine.py::test_case_{i:02}" for i in range(12)]
    ids.append("test_engine.py::test_indirect")
    return base, head, ids


def reply(action="keep", **kw):
    return json.dumps(dict(action=action, risk="offset changed", **kw))


def pick(slot, evidence):
    return {"slot": slot, "evidence": evidence}


def run(case, *replies, budget=2):
    llm = ScriptedLLM({"review_priority": list(replies)})
    result = prioritize_with_agent(*case, budget=budget, client_factory=lambda: llm)
    assert result["requires_full_ci"] is True
    assert result["review"]["turns"] == len(llm.prompts) <= 2
    assert len(result["review"]["usage"]) == len(llm.calls)
    return result


def test_move_outside_budget_ahead_of_leader(case):
    r = run(case, reply("promote", picks=[pick(4, "assert offset() == 3")]))
    assert [t["id"] for t in r["tests"]] == [case[2][3], case[2][0]]
    assert r["review"]["baseline"] == case[2][:2]
    assert r["review"]["status"] == "promote"


def test_search_can_rescue_unscored_test(case):
    lookup = reply("search", queries=["via_fixture"])
    r = run(case, lookup, reply("promote", picks=[pick(11, "assert via_fixture() == 3")]))
    assert r["review"]["actions"][0]["matches"] == [case[2][-1]]
    assert r["tests"][0]["id"] == case[2][-1]
    assert r["tests"][0]["score"] is None
    assert len(r["tests"]) == 2


def test_keep_after_no_hit(case):
    r = run(case, reply("search", queries=["[.*]"]), reply())
    assert r["review"]["actions"][0]["matches"] == []
    assert r["review"]["status"] == "keep"
    assert r["tests"] == prioritize(*case, budget=2)["tests"]


@pytest.mark.parametrize("bad", [
    "garbage", reply("search", queries=["offset"]),
    reply("search", queries=["  "]), reply("promote", picks=[]),
    reply("keep", picks=[pick(1, "assert offset() == 0")]),
    reply("promote", picks=[pick(1, "assert offset() == 1")]),
    reply("promote", picks=[pick(1, "def test_case_00():")]),
    reply("promote", picks=[pick(11, "assert via_fixture() == 3")]),
    reply("promote", picks=[pick(1, "assert offset() == 0")] * 2),
    reply("promote", picks=[pick(True, "assert offset() == 0")]),
    reply("promote", picks=[pick(1, "assert offset() == 0")], shell="run"),
])
def test_untrusted_reply_cannot_change_static_plan(case, bad):
    r = run(case, bad)
    assert r["review"]["status"] == "fallback"
    assert r["tests"] == prioritize(*case, budget=2)["tests"]


def test_timeout_is_sanitized(case):
    def timeout(_):
        raise TimeoutError("sensitive error text")
    r = run(case, timeout)
    assert r["review"]["error"] == "TimeoutError"
    assert "sensitive" not in json.dumps(r)
    assert r["tests"] == prioritize(*case, budget=2)["tests"]


def test_full_suite_never_contacts_model(case):
    base, _, ids = case
    r = prioritize_with_agent(base, base, ids, client_factory=lambda: pytest.fail("client"))
    assert r["mode"] == "full_suite" and r["review"]["status"] == "skipped"


def test_budget_validation(case):
    with pytest.raises(ValueError):
        run(case, reply(), budget=0)
    picks = [pick(1, "assert offset() == 0"), pick(2, "assert offset() == 1")]
    r = run(case, reply("promote", picks=picks), budget=1)
    assert r["review"]["status"] == "fallback" and len(r["tests"]) == 1


def test_cli_opt_in_only(case, tmp_path, capsys, monkeypatch):
    ids = tmp_path / "ids.json"
    ids.write_text(json.dumps(case[2]))
    args = ["prioritize", "--base", str(case[0]), "--head", str(case[1]),
            "--tests", str(ids), "--budget", "2"]
    llm = ScriptedLLM({"review_priority": [reply()]})
    monkeypatch.setattr("testagent.priority_agent.review_client", lambda cfg: llm)
    main(args)
    static = json.loads(capsys.readouterr().out)
    assert "review" not in static and not llm.calls
    main([*args, "--agent"])
    r = json.loads(capsys.readouterr().out)
    assert r["tests"] == static["tests"] and len(llm.calls) == 1


def test_openai_compatible_roundtrip(case, monkeypatch):
    """Exercise the actual SDK, including token accounting, without any network."""
    import importlib
    from testagent.llm import LLMConfig
    from testagent.priority_agent import review_client

    requests = []

    def respond(request, **kwargs):
        http = importlib.import_module(type(request).__module__.split(".")[0])
        assert request.url.path == "/v1/chat/completions"
        data = json.loads(request.content)
        assert data["model"] == "local-test"
        requests.append(data)
        answer = (reply("search", queries=["via_fixture"]) if len(requests) == 1
                  else reply("promote", picks=[pick(11, "assert via_fixture() == 3")]))
        return http.Response(200, request=request, json={
            "id": "test", "object": "chat.completion", "created": 0, "model": "local-test",
            "choices": [{"index": 0, "message": {"role": "assistant", "content": answer},
                         "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 150, "completion_tokens": 30, "total_tokens": 180},
        })

    cfg = LLMConfig(model="local-test", api_key_env="TEST_UNUSED_KEY")
    llm = review_client(cfg)
    monkeypatch.setattr(llm.client._client, "send", respond)
    result = prioritize_with_agent(*case, budget=2, client_factory=lambda: llm)
    assert len(requests) == 2, result["review"]
    assert result["tests"][0]["id"] == case[2][-1]
    assert sum(u["prompt_tokens"] for u in result["review"]["usage"]) == 300
    assert sum(u["completion_tokens"] for u in result["review"]["usage"]) == 60
