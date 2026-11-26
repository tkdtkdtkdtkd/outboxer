import hashlib
import hmac
import ipaddress
import socket
import time
from urllib.parse import urlparse


def hash_api_key(api_key: str) -> str:
    return hashlib.sha256(api_key.encode("utf-8")).hexdigest()


def generate_signature(secret: str, timestamp: int, payload_bytes: bytes) -> str:
    # Stripe-style signature format: t=<timestamp>,v1=<hex_hmac>
    to_sign = f"{timestamp}.".encode("utf-8") + payload_bytes
    signature = hmac.new(secret.encode("utf-8"), to_sign, hashlib.sha256).hexdigest()
    return f"t={timestamp},v1={signature}"


def verify_signature(secret: str, payload_bytes: bytes, header_value: str, tolerance_seconds: int = 300) -> bool:
    try:
        parts = dict(item.split("=", 1) for item in header_value.split(","))
        timestamp = int(parts["t"])
        signature = parts["v1"]
    except (KeyError, ValueError):
        return False

    current_time = int(time.time())
    if tolerance_seconds > 0 and abs(current_time - timestamp) > tolerance_seconds:
        return False

    expected_sig = generate_signature(secret, timestamp, payload_bytes).split("v1=")[1]
    return hmac.compare_digest(signature, expected_sig)


def is_safe_webhook_url(url: str, allow_private: bool = False) -> tuple[bool, str]:
    """
    Validates URL to protect against SSRF and DNS rebinding attacks.
    Blocks private networks, localhost, link-local, loopback, multicast, and non-http(s) schemes.
    """
    try:
        parsed = urlparse(url)
    except Exception as e:
        return False, f"Invalid URL structure: {e}"

    if parsed.scheme not in ("http", "https"):
        return False, f"Scheme {parsed.scheme} is not supported. Use http or https."

    hostname = parsed.hostname
    if not hostname:
        return False, "URL missing host"

    if hostname.lower() in ("localhost", "127.0.0.1", "::1") and not allow_private:
        return False, "Destination points to localhost"

    try:
        # Resolve all IPs for the hostname to prevent pointing to private internal services
        addr_info = socket.getaddrinfo(hostname, parsed.port or (443 if parsed.scheme == "https" else 80))
    except socket.gaierror as e:
        return False, f"Hostname resolution failed: {e}"

    for _, _, _, _, sockaddr in addr_info:
        ip_str = sockaddr[0]
        try:
            ip = ipaddress.ip_address(ip_str)
            if not allow_private:
                if (
                    ip.is_private
                    or ip.is_loopback
                    or ip.is_link_local
                    or ip.is_multicast
                    or ip.is_reserved
                    or ip.is_unspecified
                ):
                    return False, f"Destination resolves to non-routable/private IP: {ip_str}"
        except ValueError:
            return False, f"Invalid IP address resolved: {ip_str}"

    return True, "Safe"
