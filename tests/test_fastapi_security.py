from types import SimpleNamespace

import pytest

from api.fastapi_app import create_app
from security.auth import TokenAuth


def test_fastapi_adapter_requires_configured_token_and_protects_state():
    pytest.importorskip("fastapi")
    with pytest.raises(RuntimeError, match="ROGUE_QUANT_AUTH_TOKEN"):
        create_app(SimpleNamespace(auth=TokenAuth("")))

    app = create_app(SimpleNamespace(auth=TokenAuth("test-token")))
    state_route = next(route for route in app.routes if route.path == "/api/state")
    assert len(state_route.dependencies) == 1
