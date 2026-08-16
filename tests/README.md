# LocalAgent Test Layout

The test suite follows the runtime boundaries used by the application:

- `agents/`: Fast, Search, Team graph contracts and middleware behavior.
- `api/`: HTTP route, authentication, permissions, project and session behavior.
- `infra/`: Redis, MongoDB, checkpoint, task, MCP, Skill, Sandbox and artifact boundaries.
- `unit/`: isolated pure logic tests that do not need service dependencies.
- `events/`: event schema and replay fixtures when event payload compatibility is tested.
- `deploy/`: Docker and environment wiring checks.

The existing root tests remain as compatibility smoke tests. New tests should be placed in
the directory matching the boundary being tested. Tests must use fakes for LLM, MCP and
Daytona unless a separately named integration test explicitly opts into external services.

Run the complete offline suite with:

```powershell
docker compose --profile test run --rm localagent-test
```
