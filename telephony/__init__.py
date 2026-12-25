"""Phone calls through each business's own Plivo sub-account (decision.md D74).

Shared by the dashboard API (which places calls) and the voice server, agent/phone.py (which
answers them), so it has no Pipecat or FastAPI imports:

    vault   the Plivo Auth Token encrypted in the database, and the one-time call links
    plivo   Plivo's REST API (standard library only), its request signatures and Stream XML
"""
