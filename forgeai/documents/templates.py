"""Tenant-editable email templates and branding, rendered in a Jinja2 sandbox.

Templates only see a prepared context (money is preformatted from integer cents). ``StrictUndefined`` turns typos into
validation errors, the sandbox blocks attribute access to internals, and HTML bodies are auto-escaped.
"""
from __future__ import annotations

from typing import Any

from jinja2 import StrictUndefined, TemplateError
from jinja2.sandbox import ImmutableSandboxedEnvironment

KINDS = ("branding", "quotation_email", "order_confirmation_email")
MAX_TEMPLATE = 20_000

DEFAULT_BRANDING: dict[str, str] = {
    "name": "ForgeAI Demo Industrial Supply",
    "address": "100 Foundry Way\nChicago, IL 60601\nUnited States",
    "email": "sales@forgeai-demo.example",
    "phone": "+1 (312) 555-0100",
    "terms": "Prices in USD, excluding taxes and freight. Payment terms: net 30 days. Delivery subject to stock at order "
             "confirmation. This quotation is valid until the date shown and is subject to our standard terms of sale.",
    "signature": "ForgeAI Sales Team",
    "footer": "ForgeAI Demo Industrial Supply · Demo data only · Not a legal offer",
    "accent": "#1f4e79",
}

DEFAULTS: dict[str, dict[str, str]] = {
    "quotation_email": {
        "subject": "Quotation {{ quote.number }}{% if quote.version > 1 %} (revision {{ quote.version }}){% endif %} from {{ company.name }}",
        "body_text": """Hello {{ customer.name }},

Thank you for your request. Please find quotation {{ quote.number }} attached ({{ attachment }}).

{% for line in lines %}{{ line.no }}. {{ line.sku }} {{ line.name }}: {{ line.quantity }} {{ line.unit }} x {{ line.unit_price }} = {{ line.total }}
{% endfor %}
Total: {{ quote.total }} {{ quote.currency }}
Valid until: {{ quote.valid_until }}

{{ company.terms }}

To accept, reply to this email or contact your account manager.

{{ company.signature }}
{{ company.name }} · {{ company.phone }}""",
        "body_html": """<p>Hello {{ customer.name }},</p>
<p>Thank you for your request. Please find quotation <strong>{{ quote.number }}</strong> attached ({{ attachment }}).</p>
<table style="border-collapse:collapse;font-family:Arial,sans-serif;font-size:13px">
<tr style="background:{{ company.accent }};color:#fff"><th style="padding:4px 8px;text-align:left">SKU</th><th style="padding:4px 8px;text-align:left">Item</th><th style="padding:4px 8px;text-align:right">Qty</th><th style="padding:4px 8px;text-align:right">Unit price</th><th style="padding:4px 8px;text-align:right">Total</th></tr>
{% for line in lines %}<tr><td style="padding:4px 8px">{{ line.sku }}</td><td style="padding:4px 8px">{{ line.name }}</td><td style="padding:4px 8px;text-align:right">{{ line.quantity }} {{ line.unit }}</td><td style="padding:4px 8px;text-align:right">{{ line.unit_price }}</td><td style="padding:4px 8px;text-align:right">{{ line.total }}</td></tr>
{% endfor %}<tr><td colspan="4" style="padding:4px 8px;text-align:right"><strong>Total</strong></td><td style="padding:4px 8px;text-align:right"><strong>{{ quote.total }}</strong></td></tr>
</table>
<p>Valid until {{ quote.valid_until }}.</p>
<p style="color:#555;font-size:12px">{{ company.terms }}</p>
<p>{{ company.signature }}<br>{{ company.name }} · {{ company.phone }}</p>""",
    },
    "order_confirmation_email": {
        "subject": "Order confirmation {{ order.number }} ({{ quote.number }})",
        "body_text": """Hello {{ customer.name }},

Thank you for your order. Order {{ order.number }} for quotation {{ quote.number }} has been received and the stock is reserved.

Order total: {{ order.total }} {{ quote.currency }}
The order confirmation is attached ({{ attachment }}).

{{ company.signature }}
{{ company.name }}""",
        "body_html": """<p>Hello {{ customer.name }},</p>
<p>Thank you for your order. Order <strong>{{ order.number }}</strong> for quotation {{ quote.number }} has been received and the stock is reserved.</p>
<p>Order total: <strong>{{ order.total }}</strong> {{ quote.currency }}. The order confirmation is attached ({{ attachment }}).</p>
<p>{{ company.signature }}<br>{{ company.name }}</p>""",
    },
}

_text_env = ImmutableSandboxedEnvironment(undefined=StrictUndefined, autoescape=False, keep_trailing_newline=False)
_html_env = ImmutableSandboxedEnvironment(undefined=StrictUndefined, autoescape=True)


def render_message(template: dict[str, str], context: dict[str, Any]) -> dict[str, str]:
    """Render subject/body_text/body_html. Raises ValueError with a readable message on template errors."""
    try:
        subject = _text_env.from_string(template["subject"]).render(context)
        text = _text_env.from_string(template["body_text"]).render(context)
        html = _html_env.from_string(template["body_html"]).render(context) if template.get("body_html") else None
    except TemplateError as exc:
        raise ValueError(f"Template error: {exc}") from exc
    subject = " ".join(subject.split())  # no CR/LF: prevents header injection
    if not subject:
        raise ValueError("Template error: subject renders empty")
    return {"subject": subject[:300], "body_text": text, "body_html": html}


def validate(kind: str, template: dict[str, Any]) -> None:
    """Render against sample data so broken templates are rejected before they're saved."""
    if kind == "branding":
        for key in DEFAULT_BRANDING:
            if not isinstance(template.get(key, ""), str) or len(template.get(key, "")) > 2000:
                raise ValueError(f"Branding field {key!r} must be text up to 2000 characters")
        accent = template.get("accent", DEFAULT_BRANDING["accent"])
        if not (len(accent) == 7 and accent.startswith("#") and all(c in "0123456789abcdefABCDEF" for c in accent[1:])):
            raise ValueError("Accent must be a hex colour like #1f4e79")
        return
    for key in ("subject", "body_text", "body_html"):
        if len(template.get(key) or "") > MAX_TEMPLATE:
            raise ValueError(f"{key} exceeds {MAX_TEMPLATE} characters")
    render_message(template, sample_context())


def sample_context() -> dict[str, Any]:
    return {
        "company": DEFAULT_BRANDING,
        "customer": {"name": "Sample Customer Ltd", "code": "C0", "email": "buyer@sample.example"},
        "quote": {"number": "Q-2026-000001", "version": 1, "date": "2026-01-15", "valid_until": "2026-02-14", "total": "$1,234.50",
                  "currency": "USD", "approved_by": "manager@sample.example", "approved_at": "2026-01-15"},
        "delivery": {"date": "2027-03-15", "location": "Plant 2", "incoterm": "DAP"},
        "order": {"number": "SO-2026-000001", "total": "$1,234.50", "date": "2026-01-20"},
        "lines": [{"no": 1, "sku": "SKU-001", "name": "Sample item", "quantity": 10, "unit": "kg", "unit_price": "$123.45", "total": "$1,234.50"}],
        "attachment": "Q-2026-000001-v1.pdf",
    }
