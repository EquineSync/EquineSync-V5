"""Bounded local test run: no shared application lifespan or external sockets.
This is not a substitute for required CI; repository conftest is excluded.
"""
import os
import pathlib
import socket
import sys

backend = pathlib.Path(sys.argv[1]).resolve() / "backend"
os.chdir(backend)
sys.path[:0] = [str(backend), str(backend / "tests")]
os.environ.update({
    "MONGO_URL": "mongodb://127.0.0.1:1/?connectTimeoutMS=50&serverSelectionTimeoutMS=50",
    "DB_NAME": "equinesync_test_ci_repair_no_network",
    "APP_ENV": "test", "ENVIRONMENT": "test",
    "JWT_SECRET": "equinesync-test-jwt-secret-not-for-production-use",
    "CORS_ORIGINS": "*", "RATE_LIMIT_ENABLED": "false",
    "STRIPE_API_KEY": "sk_test_equinesync_placeholder",
    "STRIPE_WEBHOOK_SECRET": "whsec_test_equinesync_placeholder",
    "RESEND_API_KEY": "re_test_equinesync_placeholder",
    "EMAIL_FROM": "tests@equinesync.invalid",
    "REACT_APP_BACKEND_URL": "http://127.0.0.1:1",
    "PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1",
})
attempts = []
def fence(event, args):
    if event in {"socket.connect", "socket.connect_ex", "socket.getaddrinfo", "socket.bind", "socket.sendto"}:
        attempts.append(event)
        raise RuntimeError("Local repair validation blocks network: " + event)
    if event in {"subprocess.Popen", "os.system", "os.exec", "os.posix_spawn"}:
        attempts.append(event)
        raise RuntimeError("Local repair validation blocks child processes: " + event)
sys.addaudithook(fence)
import pytest
result = pytest.main(["--noconftest", "-p", "no:cacheprovider", "-q", *sys.argv[2:]])
print("ISOLATION: shared conftest/lifespan excluded; network/process attempts=" + repr(attempts))
sys.exit(result if not attempts else 90)
