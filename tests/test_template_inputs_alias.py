"""Regression tests for template inputs whose model declares field aliases.

The names a template may reference come from the *validation* JSON schema of
``inputs_type`` (which uses aliases), so the render context must use the same
aliased keys. See https://github.com/pydantic/logfire/issues/2915.
"""

from __future__ import annotations

from pydantic import BaseModel, Field

import logfire


def test_template_inputs_alias_renders_under_declared_name():
    """A template using the declared (alias) name must render, not be empty."""
    logfire.configure(send_to_logfire=False, console=False)

    class Inputs(BaseModel):
        user_name: str = Field(alias='userName')

    # The validation schema declares the alias as the usable template name.
    assert list(Inputs.model_json_schema()['properties']) == ['userName']

    var = logfire.template_var(
        name='greeting',
        type=str,
        default='Hello {{userName}}',
        inputs_type=Inputs,
        template_mismatch_policy='error',
    )
    assert var.get(Inputs(userName='Alice')).value == 'Hello Alice'


def test_template_inputs_without_alias_still_renders():
    """Models without aliases keep using plain field names."""
    logfire.configure(send_to_logfire=False, console=False)

    class Inputs(BaseModel):
        user_name: str

    var = logfire.template_var(
        name='greeting_plain',
        type=str,
        default='Hello {{user_name}}',
        inputs_type=Inputs,
    )
    assert var.get(Inputs(user_name='Bob')).value == 'Hello Bob'
