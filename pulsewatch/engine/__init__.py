"""Check engine: pure Python, no Django.

Rules (AGENTS.md 5.1): never import Django or other PulseWatch apps from here. Input is a
`CheckSpec`, output a `CheckOutcome`; failures are reported as language-neutral
`ErrorType` codes plus a short English technical detail.
"""
