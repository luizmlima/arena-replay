"""Strict, optional sandbox notification authentication; no payment decisions here."""
import hashlib
import hmac
import re
import time


def valid_signature(secret: str, provider_id: str, request_id: str, signature: str, *, now=None) -> bool:
    # Orders IDs are case-sensitive. Require all manifest fields in this pilot.
    if not secret or not re.fullmatch(r'ORDTST[A-Za-z0-9_-]{1,100}', provider_id):
        return False
    if not re.fullmatch(r'[A-Za-z0-9_-]{1,128}', request_id) or len(signature) > 256:
        return False
    fields = {}
    for item in signature.split(','):
        key, sep, value = item.strip().partition('=')
        if not sep or key in fields or key not in ('ts', 'v1'):
            return False
        fields[key] = value
    ts, digest = fields.get('ts', ''), fields.get('v1', '')
    if not re.fullmatch(r'(?:[0-9]{10}|[0-9]{13})', ts) or not re.fullmatch(r'[a-fA-F0-9]{64}', digest):
        return False
    seconds = int(ts) / (1000 if len(ts) == 13 else 1)
    if abs((time.time() if now is None else now) - seconds) > 300:
        return False
    manifest = f'id:{provider_id};request-id:{request_id};ts:{ts};'
    expected = hmac.new(secret.encode(), manifest.encode(), hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, digest.lower())
