import json
import pytest

from testagent.cli import main
from testagent.priority import prioritize, read_ids


@pytest.fixture
def change(tmp_path):
    old, new = tmp_path / "before", tmp_path / "after"
    for root, msg in [(old, "expected a non-empty filename"), (new, "no filename")]:
        root.mkdir()
        (root / "api.py").write_text(f'def load(): raise ValueError("{msg}")')
        (root / "test_api.py").write_text(
            'raise RuntimeError("the ranker must never import this")\n'
            'class TestA:\n    def test_load(self): assert "expected a non-empty filename" in msg\n'
            'class TestB:\n    def test_load(self): assert load()\n'
        )
    ids = ["test_api.py::TestB::test_load", "test_api.py::TestA::test_load[x::y]",
           "test_api.py::TestA::test_load[z - w]"]
    return old, new, ids


def test_changed_literal_ranks_both_parameters_and_preserves_class(change):
    old, new, ids = change
    out = prioritize(old, new, ids, 2)
    assert [t["id"] for t in out["tests"]] == ids[1:]
    assert out["requires_full_ci"] and out["total"] == 3
    assert out == prioritize(old, new, reversed(ids), 2)


def test_coverage_uses_old_line_numbers(change):
    old, new, ids = change
    (new / "api.py").write_text('value = 2\n' + (old / "api.py").read_text())
    result = prioritize(old, new, ids, 1, {ids[0]: {"api.py": [1]}})
    assert result["tests"][0]["id"] == ids[0]
    assert result["tests"][0]["signals"]["covered_lines"] == 1


def test_fallback_is_explicit(change):
    old, new, ids = change
    assert prioritize(old, old, ids)["mode"] == "full_suite"
    assert prioritize(old, new, ["missing.py::test_x"])["mode"] == "full_suite"


@pytest.mark.parametrize("ids", [[], ["../oops.py::test"], ["/etc/a.py::test"], ["test_x"]])
def test_invalid_ids_rejected(change, ids):
    with pytest.raises(ValueError):
        prioritize(*change[:2], ids)


def test_cli_pytest_and_json_formats(change, tmp_path, capsys):
    old, new, ids = change
    path = tmp_path / "tests.txt"
    path.write_text("\n".join(ids + ["", "3 tests collected"]))
    main(["prioritize", "--base", str(old), "--head", str(new), "--tests", str(path), "--budget", "1"])
    assert json.loads(capsys.readouterr().out)["tests"][0]["id"] == ids[1]
    for value in (ids, dict.fromkeys(ids)):
        path.write_text(json.dumps(value))
        assert read_ids(path) == ids


def test_collect_only_with_doctests(change, tmp_path):
    old, new, ids = change
    path = tmp_path / "cases.txt"
    path.write_text("guide.txt::guide.txt\n" + ids[1])
    result = prioritize(old, new, read_ids(path))
    assert result["total"] == 2
    assert result["tests"][0]["id"] == ids[1]
    assert prioritize(old, new, ["guide.txt::guide.txt"])["mode"] == "full_suite"
