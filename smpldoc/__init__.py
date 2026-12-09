"""smpldoc Community Edition."""

# The released version. The release workflow refuses a tag that does not match it.
__version__ = "0.1.0"

# Sent to the relay on every call. Cloudflare refuses Python's default agent (error 1010).
USER_AGENT = f"smpldoc-ce/{__version__}"
