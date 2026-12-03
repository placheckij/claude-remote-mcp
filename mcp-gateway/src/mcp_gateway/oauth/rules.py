"""What the server accepts: its scope and redirect URIs, how long tokens and sign-ins
last, and how many wrong passphrases it takes."""

# The one scope there is: control of the agents.
SCOPE = "agents"
# The hosted Claude apps (web, desktop, mobile) all come back through this URL; no other
# may be registered, so a sign-in can't hand a code to anyone else.
REDIRECT_URIS = frozenset({"https://claude.ai/api/mcp/auth_callback"})
LOGIN_PATH = "/login"
ACCESS_TOKEN_TTL_S = 3600
REFRESH_TOKEN_TTL_S = 90 * 24 * 3600
CODE_TTL_S = 300
LOGIN_TTL_S = 600
# Registering and starting a sign-in need no credentials; this bounds what either can make
# the server hold in memory.
MAX_PENDING = 100
# Wrong passphrases: a sign-in link dies after this many,
MAX_TRIES_PER_SIGN_IN = 5
# a source address that made this many within the window is refused until they age out
# (per source, so a stranger guessing doesn't lock the owner out),
MAX_FAILURES = 10
# and this many from all sources together stop every sign-in: changing addresses doesn't
# buy more guesses than that.
MAX_FAILURES_ALL = 100
FAILURE_WINDOW_S = 900
# Sources tracked at once. A full table is never cleared early (that would forget a
# guesser); a new source then only counts toward MAX_FAILURES_ALL.
MAX_SOURCES = 1000
# The client id that tokens accepted through the static MCP_GATEWAY_TOKEN carry.
STATIC_TOKEN_CLIENT = "static-token"
