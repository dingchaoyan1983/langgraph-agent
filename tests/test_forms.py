import pytest

from lgagent.forms import FormField, FormOption, InvalidAnswer, validate_answer

FIELDS = [
    FormField(key="name", type="string"),
    FormField(key="color", type="string", options=[FormOption(value="red"), FormOption(value="blue")]),
    FormField(key="nick", type="string", options=[FormOption(value="a")], custom=True),
    FormField(key="age", type="integer"),
    FormField(key="score", type="number"),
    FormField(key="ok", type="boolean"),
    FormField(key="tags", type="multiselect", options=[FormOption(value="x"), FormOption(value="y")]),
]
VALID = {"name": "Ada", "color": "red", "nick": "free text", "age": 3, "score": 1.5, "ok": True, "tags": ["x"]}


def test_accepts_a_valid_answer():
    assert validate_answer(FIELDS, VALID) == VALID


@pytest.mark.parametrize(
    "patch",
    [
        {"color": "green"},
        {"age": 1.5},
        {"age": True},
        {"ok": "yes"},
        {"tags": ["z"]},
        {"extra": 1},
    ],
)
def test_rejects_an_invalid_answer(patch):
    with pytest.raises(InvalidAnswer):
        validate_answer(FIELDS, {**VALID, **patch})


def test_rejects_a_missing_field():
    with pytest.raises(InvalidAnswer):
        validate_answer(FIELDS, {k: v for k, v in VALID.items() if k != "name"})


def test_schema_tells_the_model_how_to_offer_a_free_text_box():
    from lgagent.tools import AskForm

    custom = AskForm.model_json_schema()['$defs']['FormField']['properties']['custom']
    assert 'free text' in custom['description']



def test_a_blank_option_is_rejected_so_the_model_must_use_a_field_without_options_for_typing():
    from lgagent.tools import AskForm

    args = {"fields": [{"key": "keyword", "type": "string", "label": "keyword", "options": [{"value": ""}]}]}
    with pytest.raises(ValueError):
        AskForm.model_validate(args)


def test_an_optional_field_may_be_left_out_and_then_is_not_in_the_answer():
    fields = [FormField(key="city", type="string"), FormField(key="keyword", type="string", required=False), FormField(key="size", type="string", options=[FormOption(value="S")], required=False)]
    assert validate_answer(fields, {"city": "Paris"}) == {"city": "Paris"}
    assert validate_answer(fields, {"city": "Paris", "keyword": "x", "size": None}) == {"city": "Paris", "keyword": "x"}
    with pytest.raises(InvalidAnswer):
        validate_answer(fields, {"keyword": "x"})
    with pytest.raises(InvalidAnswer):
        validate_answer(fields, {"city": "Paris", "size": "XL"})
