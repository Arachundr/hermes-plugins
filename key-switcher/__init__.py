"""key-switcher: the Python half is only the dashboard backend (dashboard/plugin_api.py).

No tools, no hooks — the desktop dropdown calls the backend over
/api/plugins/key-switcher/.
"""


def register(ctx):
    return None