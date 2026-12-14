# Lighting server

The [server package](src/server/) owns the HTTP API, WebSocket sessions and
[browser assets](src/server/static/). The root application builds and installs
it as `govee_h6870.server`. Its dependencies live in the root `server` extra.

From the repository root, run `python -m pip install -e ".[server]"` and
`govee-h6870-server --help`. Both `python -m govee_h6870.server` and the legacy
`python -m govee_h6870.engine.server` use the same application factory.

Keep browser URLs relative for Home Assistant Ingress. Run
`node --test tests/test_*.js` and the [application checks](../../CONTRIBUTING.md)
after changing assets or routes. The [add-on](../../addon_h6870_engine/) uses
this same distribution.
