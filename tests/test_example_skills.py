from pathlib import Path

from lgagent.skills import load_skills


def test_the_standardization_mapping_skill_loads_and_mentions_its_tool():
    skills = load_skills(Path(__file__).parent.parent / "examples" / "skills")
    skill = skills["standardization-mapping"]
    assert "ProposeMapping" in skill.read()
