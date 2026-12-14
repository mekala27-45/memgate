# Contributing

Run the tests before and after a change:

```bash
PYTHONPATH=src python3 -m unittest discover -s tests -v
PYTHONPATH=src python3 -m memgate demo
PYTHONPATH=src python3 -m memgate evaluate
```

Rules I hold this project to:

- Every new read path must go through the same visibility rule, with a leak probe in the evaluation.
- Every control claim needs a test that would fail without the enforcement.
- Error messages and audit entries never carry fact values.
- Limits get documented in the README in the same change that introduces them.
- No new dependency without a clear reason. The standard library is enough so far.
