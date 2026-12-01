"""cost-meter: the Python half is only the dashboard backend (dashboard/plugin_api.py).

No tools, no hooks — the desktop pane calls the backend over /api/plugins/cost-meter/.
"""


def register(ctx):
    return None
