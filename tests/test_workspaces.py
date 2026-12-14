from agent_tower.config import workspace_for


def test_workspace_for(tmp_path):
    research = tmp_path / "research"
    nested = research / "deep"
    roots = [str(research), str(nested)]
    assert workspace_for(str(research / "app"), roots) == str(research)
    assert workspace_for(str(nested / "x"), roots) == str(nested)   # most specific wins
    assert workspace_for(str(research), roots) == str(research)
    assert workspace_for(str(tmp_path / "research-other"), roots) == ""   # prefix is not a parent
    assert workspace_for(str(tmp_path / "work"), roots) == ""
    assert workspace_for(None, roots) == ""
    assert workspace_for(str(research / "app"), []) == ""
