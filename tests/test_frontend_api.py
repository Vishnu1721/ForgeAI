"""Contract tests for the endpoints consumed by the Next.js frontend."""
from fastapi.testclient import TestClient
from app import app

client = TestClient(app)
SALES = {'Authorization': 'Bearer demo-sales'}
OTHER = {'Authorization': 'Bearer other-sales'}


def test_me():
    me = client.get('/api/me', headers=SALES).json()
    assert me['tenant'] == 'demo' and me['role'] == 'sales' and me['demo'] is True and 'cost:read' not in me['permissions']
    assert client.get('/api/me').status_code == 401


def test_quote_detail_and_workflow_list():
    q = client.post('/api/rfq', json={'customer': 'C2', 'text': '20 L of Ethanol 99%', 'source_id': 'fe-detail'}, headers=SALES).json()
    detail = client.get(f"/api/quotes/{q['id']}", headers=SALES)
    assert detail.status_code == 200
    body = detail.json()
    assert body['id'] == q['id'] and body['workflow']['status'] == 'awaiting_approval' and body['workflow']['engine'] == 'langgraph' and body['created_at']
    assert client.get(f"/api/quotes/{q['id']}", headers=OTHER).status_code == 404
    runs = client.get('/api/workflows', headers=SALES)
    assert any(r['id'] == q['id'] and r['items'] == 1 for r in runs.json())
    assert client.get('/api/workflows', headers=OTHER).json() == []


def test_list_pagination_search_sort():
    r = client.get('/api/products?page=1&page_size=2&sort=-cost', headers={'Authorization': 'Bearer demo-manager'})
    assert r.status_code == 200 and r.headers['X-Total-Count'] == '5'
    items = r.json()
    assert len(items) == 2 and items[0]['cost'] >= items[1]['cost']
    found = client.get('/api/products?q=ethanol', headers=SALES).json()
    assert [p['id'] for p in found] == ['SKU-002']
    assert client.get('/api/products?sort=bad;drop', headers=SALES).status_code == 422
    assert client.get('/api/products?page_size=5000', headers=SALES).status_code == 422


def test_status_filter_and_audit_metadata():
    client.post('/api/rfq', json={'customer': 'C1', 'text': '3 kg of unobtainium', 'source_id': 'fe-clar'}, headers=SALES)
    clar = client.get('/api/quotes?status=clarification', headers=SALES).json()
    assert clar and all(q['status'] == 'clarification' for q in clar)
    audit = client.get('/api/audit?sort=-created_at', headers=SALES).json()
    assert audit[0]['created_at'] and audit[0]['actor'] == 'demo-sales' and audit[0]['actor_role'] == 'sales'
