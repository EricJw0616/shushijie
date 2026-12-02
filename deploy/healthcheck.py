"""Check the local HTTP service without an external call or a model request."""
import json
import urllib.request

opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
request = urllib.request.Request('http://127.0.0.1:8943/api/version')
with opener.open(request, timeout=3) as response:
    data = json.load(response)
    if response.status != 200 or not data.get('ok') or not data.get('v'):
        raise SystemExit(1)
