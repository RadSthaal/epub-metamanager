# Contributing

Thank you for your interest in contributing to **EPUB MetaManager**!

## Development Principles

- **Offline-first & lightweight:** Core editing must never require network access, external databases, or heavy frameworks.
- **File integrity first:** Never modify or damage users' original EPUB or PDF files. All edits stay in memory until explicitly saved, and saves must remain atomic with backup support.
- **Cross-platform compatibility:** Changes should support Windows, Linux, and macOS using Python 3.11+ and Tkinter/ttk.
- **No copyrighted fixtures or secrets:** Never commit commercial EPUB/PDF files, copyrighted cover art, personal configuration files, or real API keys. Always generate synthetic test fixtures in temporary directories.

## Local Setup

```bash
python -m venv .venv
# Windows PowerShell: .venv\Scripts\Activate.ps1
# Linux / macOS:      source .venv/bin/activate
pip install -r requirements-dev.txt
pytest -v tests
```

Run from source:

```bash
python main.py
```

## Commit Messages & Public Presentation

Keep commit messages, pull requests, release notes, source comments, and public documentation professional and user-oriented:

- Use concise, descriptive [Conventional Commits](https://www.conventionalcommits.org/) style messages (for example: `fix: preserve EPUB creator identities and refinements`, `feat: add native document validation`, `refactor: consolidate document transaction handling`, `test: strengthen metadata preservation coverage`, `docs: prepare beta.5 release notes`).
- Describe actual technical changes rather than internal development workflows, agent conversations, or internal tracking identifiers.
- Never include private test files, private corpus details, personal paths, or internal verification logs in tracked files or public documentation.
- Preserve legally required attribution, third-party license notices, provenance details, and accurate security disclosures and known limitations.

## Pull Request Guidelines

1. Work on a feature or bugfix branch from `main`.
2. Add or update automated tests under `tests/` for every bug fix or new feature.
3. Run the full test suite (`pytest -v tests`) and ensure all tests pass.
4. Run `pip-audit` if modifying dependencies, and update `THIRD_PARTY_NOTICES.md` if adding a dependency.
5. Keep commits focused, clear, and reviewable.
6. Ensure `PRIVACY.md` and `README.md` accurately reflect any user-visible changes.
