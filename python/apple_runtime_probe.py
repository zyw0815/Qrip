"""Read-only native handshake shared by the independent Lima and WSL hosts."""
import httpx
from apple_worker import has_work, install_client


async def probe_native(url, *, previously_verified=False):
    try:
        from gamdl.api.wrapper import WrapperApi
        async with httpx.AsyncClient(trust_env=False, follow_redirects=False, timeout=2) as client:
            info = await client.get(url + '/info')
            info.raise_for_status()
            WrapperApi.validate_info(info.json())
            # /info is static; /session enters the same worker as audio keys.
            # Do not interrupt downloads or wait behind a native login (#134).
            if has_work(url):
                return previously_verified
            install_client(client, url, retry_busy=False)
            reply = await client.get(url + '/session')
            if reply.status_code == 503 and previously_verified:
                error = reply.json()
                detail = error.get('error') if isinstance(error, dict) else None
                return isinstance(detail, dict) and detail.get('code') == 'worker_busy'
            if reply.status_code != 200:
                return False
            session = reply.json()
            return (isinstance(session, dict) and session.get('state') in ('logged_out', 'authenticated', 'expired')
                and isinstance(session.get('storefront'), str)
                and ('operations' not in session or (type(session['operations']) is int and session['operations'] >= 0)))
    except Exception:
        return False
