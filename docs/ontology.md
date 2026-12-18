# Ontology: proposal, confirmation, use

An ontology note says what the folders and kinds of notes in one business mean. It is a normal Markdown note with `type: ontology`, `business`, `version` (integer, 1 or higher) and sections for folders, entity types, naming conventions, relations and open questions.

## Who does what

| Step | Who | How |
|---|---|---|
| Collect evidence | anyone | `memserv infer STORE [--prefix P]` (counts only, decides nothing) |
| Draft or revise | agent | `write_note` with `type: ontology`; the server forces `status: proposed` and strips `confirmed_by`/`confirmed_at` |
| Confirm | human, on the host | `memserv ontology confirm "<path>" --by "<name>"` |
| Read | every agent | `bootstrap` returns the confirmed ontology per business (inside the token's scope) and lists open proposals |
| Change | agent proposes version + 1 as a new note; human confirms | the older confirmed version becomes `superseded` |

Confirmation is not reachable through MCP or REST, so an agent can't confirm its own proposal. A confirmed or superseded ontology can't be edited through the service (409). An older or equal version can't be confirmed after a newer one.

## Businesses beyond the built-in list

`write_note` only accepts known `business` values. Add client or other businesses in `policy.toml`:

```toml
businesses = ["kgh", "acme"]
```

## Commands

```
memserv ontology list
memserv ontology confirm "Ontology/Ontology - kgh.md" --by Batuhan
```
