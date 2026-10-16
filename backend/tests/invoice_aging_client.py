"""Older workflow fixtures perform the new explicit issuance preview step.

The timezone boundary tests use ordinary clients to exercise missing/stale
review. These clients never bypass server validation or overwrite a supplied
version, and do not acknowledge timezone settings for draft creation.
"""
import httpx
from fastapi.testclient import TestClient


def needs_review(url, kwargs):
    body = kwargs.get('json') or {}
    return ('aging_basis_version' not in body and
            (str(url).endswith('/send') and '/invoices/' in str(url)
             or str(url) == '/api/invoices' and body.get('status', 'open') != 'draft'))


def reviewed(kwargs, response):
    if response.status_code == 200 and response.json().get('basis_version'):
        return {**kwargs, 'json': {**(kwargs.get('json') or {}),
                                'aging_basis_version': response.json()['basis_version']}}
    return kwargs


class ReviewedInvoiceClient(TestClient):
    def post(self, url, **kwargs):
        if needs_review(url, kwargs):
            kwargs = reviewed(kwargs, self.get('/api/billing/aging-basis'))
        return super().post(url, **kwargs)


class ReviewedInvoiceAsyncClient(httpx.AsyncClient):
    async def post(self, url, **kwargs):
        if needs_review(url, kwargs):
            kwargs = reviewed(kwargs, await self.get('/api/billing/aging-basis'))
        return await super().post(url, **kwargs)
