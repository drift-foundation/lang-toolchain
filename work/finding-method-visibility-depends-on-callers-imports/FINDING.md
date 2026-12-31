# Finding: a `pub` method is callable only when the caller imports its module (source build)

LANGUAGE_BUG, reported from team pc's trees. `app.a` imports `std.json` and exports `pub struct H { pub n: json.JsonNode }`;
`main` imports only `app.a` and calls `h.n.clone_deep()`.

| Build | Result before the fix |
|---|---|
| stdlib as source, `main` without `import std.json` | `method 'clone_deep' exists but is not visible here`, then errors about type `Unknown` |
| the same with the import | builds |
| stdlib as a package | builds |

Spec 7.0.1: a `pub` method is accessible outside its module, subject to the visibility of its type. No import is required.
