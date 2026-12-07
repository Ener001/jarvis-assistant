"""Jarvis: a voice-first desktop AI assistant for Windows."""
__version__ = "0.1.0"

try:  # verify HTTPS with the Windows certificate store (model downloads, APIs) - helps behind TLS-inspecting proxies
    import truststore
    truststore.inject_into_ssl()
except ImportError:
    pass
