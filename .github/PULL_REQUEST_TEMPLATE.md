## What and why

<!-- What changes, and the problem it solves. Link the issue if there is one. -->

## Checklist

- [ ] `make check` passes; `make test-integration` too if the change touches Docker, PostgreSQL or S3
- [ ] tests cover the new behaviour, including failure paths
- [ ] docs updated if behaviour changed (`docs/`, README, examples; `make docs-reference` after model changes)
- [ ] the title follows Conventional Commits (`feat:`, `fix:`, `docs:` ...): it becomes the changelog entry
- [ ] no secrets, `.env` files, dumps or restored data in the change
