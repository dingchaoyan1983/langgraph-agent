from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictFloat, StrictInt, StrictStr, ValidationError, create_model


class FormOption(BaseModel):
    value: str = Field(min_length=1, pattern=r"\S", description="Text of a choice the user picks; never blank")


class FormField(BaseModel):
    key: str
    type: Literal["string", "number", "integer", "boolean", "multiselect"]
    label: str = ""
    options: list[FormOption] = Field(
        default_factory=list,
        description="Choices to pick from. A string field with no options is a free text box, so use that to let the user type something.",
    )
    custom: bool = Field(
        default=False,
        description="Set true to also show a free text box next to the options, so the user can type their own answer. "
        "Required whenever the label invites typing (an ID, a name, a keyword) while the options are only suggestions; "
        "without it the user can only pick one of the options, and a label that says 'type' misleads them. "
        "Never write an option like 'other, I will type below'.",
    )
    required: bool = Field(
        default=True,
        description="Set false for a question the user may skip, e.g. an optional filter. A skipped field is left out of the answer.",
    )


class InvalidAnswer(ValueError):
    pass


def _choice(field: FormField):
    values = tuple(o.value for o in field.options)
    return StrictStr if field.custom or not values else Literal[values]


def _value_type(field: FormField):
    match field.type:
        case "string":
            return _choice(field)
        case "number":
            return StrictInt | StrictFloat
        case "integer":
            return StrictInt
        case "boolean":
            return StrictBool
        case "multiselect":
            return list[_choice(field)]


def validate_answer(fields: list[FormField], answer: object) -> dict:
    shape = {f.key: (_value_type(f), ...) if f.required else (_value_type(f) | None, None) for f in fields}
    model = create_model("Answer", __config__=ConfigDict(extra="forbid"), **shape)
    try:
        return model.model_validate(answer).model_dump(exclude_none=True)
    except ValidationError as err:
        raise InvalidAnswer(str(err)) from err
