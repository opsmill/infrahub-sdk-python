`infrahubctl schema export` now asks Infrahub to build the export, so it needs an Infrahub server with the schema export endpoint (Infrahub 1.13.0 or later). With the default `BRIEF` mode, the files it writes differ from the files earlier versions wrote:

- `branch` on an attribute or relationship is written when it differs from the value Infrahub derives from the node or the peer.
- Values that Infrahub derives when it loads the schema, such as a `label` taken from the name, are left out.
- When an attribute has `unique: true`, the `human_friendly_id` and `uniqueness_constraints` that Infrahub derives from it are left out, and `unique` is written.
- The relationship `identifier`, `cardinality` and `optional`, and the attribute `read_only` and `choices`, are written when they differ from their default value.
- `IpamNamespace` is no longer written.
- A relationship of kind `Group`, `Profile`, `Hierarchy` or `Template` that you defined is now written. A relationship with the kind, name and identifier of one that Infrahub generates, such as `member_of_groups` or `object_template`, is written only when it differs from the relationship Infrahub generates. Earlier versions left out every relationship of kind `Group`, `Profile` or `Hierarchy`, and wrote the `object_template` relationship that Infrahub generates.
- On a `Text` or `TextArea` attribute, `regex`, `min_length` and `max_length` are written under `parameters`. On a `List` attribute, `regex` is written under `parameters`, and `min_length` and `max_length` stay at the top level. On an attribute of any other kind, these settings stay at the top level.
- NumberPool `start_range` and `end_range` are written as one entry of `ranges`.
- Each file has an `infrahub_version` field with the version of the Infrahub server that built it.
- The files hold every field the server returned, including fields that a later Infrahub release adds and this SDK version does not know.
- A value without a line break is written on one line, however long it is. Earlier versions split a value longer than about 80 characters, such as a Jinja2 template, over several lines.
- The files are laid out as `infrahubctl schema format` lays out a schema file: they start with `---` and the `yaml-language-server` comment, and the keys of each node, generic, attribute, relationship and dropdown choice are in the order that command uses. A list that holds no mapping, such as `human_friendly_id` or `uniqueness_constraints`, is written on one line, as in `[[device, name__value]]`. When a file cannot be formatted without changing a value, the command writes no file, prints the error and exits with code 1.
- The deprecated `default_filter` of a node or generic is no longer written. A `FULL` export still writes it.
- No `state` field is written on a node, generic, attribute, relationship or dropdown choice, in either mode.

`--namespaces` with a namespace that does not exist on the branch, or with a namespace reserved for Infrahub such as `Core`, now prints an error for each such namespace and exits with code 1.
