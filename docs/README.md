# Stowmesh documentation

| Document | Contents |
|---|---|
| [behaviour.md](behaviour.md) | What Stowmesh is, concepts, every warehouse process, rules for all processes, settings |
| [flows/](flows/README.md) | Flows of the scanner app as state diagrams (receiving, putaway, picking, counting, issue and loans, returns), checked against the code |
| [data-model.md](data-model.md) | Tables by area, state machines, lock order, one pick step in SQL, indexes, design decisions |
| [erp-protocol.md](erp-protocol.md) | Inbox and outbox messages, envelope, leases, ordering, partial receipts, what an adapter must do |
| [http-api.md](http-api.md) | Tokens, PIN login, roles, commands with step ids, reads, errors |
| [web-sso.md](web-sso.md) | Office web console: optional single sign-on from another system (signed one-time pass) |
| [deployment.md](deployment.md) | Database setup, schema, first data, API server, scanner app, demo |
| [decisions.md](decisions.md) | Key to the codes cited in comments and tests (`Z31`, `B10`, `K14` …) |
| [../app/README.md](../app/README.md) | Scanner app: scanning, screens, installation on rugged scanners, signing |

The schema files [`design/schema.pg.sql`](../design/schema.pg.sql),
[`design/schema.mssql.sql`](../design/schema.mssql.sql) and
[`design/schema.mariadb.sql`](../design/schema.mariadb.sql) are the source of truth for the data model.
