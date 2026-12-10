from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest

from infrahub_sdk.exceptions import FileNotValidError, ValidationError
from infrahub_sdk.utils import get_fixtures_dir
from infrahub_sdk.yaml import InfrahubFile, SchemaFile, YamlFile

here = Path(__file__).parent.resolve()


@dataclass
class InvalidInfrahubFileCase:
    name: str
    content: dict
    message: str


INVALID_INFRAHUB_FILE_CASES = [
    InvalidInfrahubFileCase(
        name="unknown-kind",
        content={"apiVersion": "infrahub.app/v1", "kind": "Schema", "spec": {}},
        message="kind | Input should be 'Menu' or 'Object', received 'Schema' (enum)",
    ),
    InvalidInfrahubFileCase(
        name="missing-spec",
        content={"apiVersion": "infrahub.app/v1", "kind": "Object"},
        message="spec | Field required (missing)",
    ),
    InvalidInfrahubFileCase(
        name="unknown-api-version",
        content={"apiVersion": "infrahub.app/v2", "kind": "Object", "spec": {}},
        message="apiVersion | Input should be 'infrahub.app/v1', received 'infrahub.app/v2' (enum)",
    ),
]


@pytest.mark.parametrize("case", [pytest.param(tc, id=tc.name) for tc in INVALID_INFRAHUB_FILE_CASES])
def test_infrahub_file_validate_content_invalid(case: InvalidInfrahubFileCase) -> None:
    infrahub_file = InfrahubFile(location=Path("some/path"), content=case.content)
    with pytest.raises(ValidationError, match=r"^some/path: ") as exc:
        infrahub_file.validate_content()

    assert exc.value.identifier == "some/path"
    assert exc.value.messages == [case.message]


def test_infrahub_file_validate_content_non_string_keys() -> None:
    # PyYAML reads unquoted keys such as `2:` and `off:` as int and bool.
    content = {"apiVersion": "infrahub.app/v1", "kind": "Object", "spec": {}, 2: "extra", False: "off"}
    infrahub_file = InfrahubFile(location=Path("some/path"), content=content)
    infrahub_file.validate_content()

    assert infrahub_file.data.spec == {}


def test_read_missing_file() -> None:
    file_name = "i_do_not_exist.yml"
    test_data_dir = here / "test_data"
    full_path = test_data_dir / file_name
    yaml_file = YamlFile(location=full_path)
    yaml_file.load_content()
    assert not yaml_file.valid
    assert yaml_file.error_message == f"{file_name}: not found at {test_data_dir}"


def test_read_incorrect_encoding() -> None:
    file_name = "schema_encoding_error.yml"
    full_path = here / "test_data" / file_name
    yaml_file = YamlFile(location=full_path)
    yaml_file.load_content()
    assert not yaml_file.valid
    assert yaml_file.error_message == f"Unable to read {file_name} with utf-8 encoding"


def test_read_multiple_files() -> None:
    file = here / "test_data/multiple_files_valid.yml"
    yaml_files = YamlFile.load_file_from_disk(path=file)
    assert len(yaml_files) == 2
    assert yaml_files[0].document_position == 1
    assert yaml_files[0].valid is True
    assert yaml_files[1].document_position == 2
    assert yaml_files[1].valid is True


def test_read_multiple_files_invalid() -> None:
    file = here / "test_data/multiple_files_valid_not_valid.yml"
    yaml_files = YamlFile.load_file_from_disk(path=file)
    assert len(yaml_files) == 2
    assert yaml_files[0].document_position == 1
    assert yaml_files[0].valid is True
    assert yaml_files[1].document_position == 2
    assert yaml_files[1].valid is False


def test_load_non_existing_folder() -> None:
    with pytest.raises(FileNotValidError) as exc:
        YamlFile.load_from_disk(paths=[get_fixtures_dir() / "does_not_exist"])
    assert "does not exist" in str(exc.value)


SCHEMA_WITH_EMPTY_KEYS = """\
---
version: "1.0"
generics:
nodes:
  - name: Device
    namespace: Dcim
    description:
    attributes:
      - name: name
        kind: Text
        parameters:
      - name: serial
        kind: Text
        parameters:
          regex:
          min_length: 3
      - name: asset
        kind: Text
        parameters: null
      - name: model
        kind: Text
        parameters:
          regex: ~
      - name: vendor
        kind: Text
        parameters:
          regex: NULL
        description: ""
"""


def _read_with_load_content(path: Path) -> list[dict[str, Any]]:
    schema_file = SchemaFile(location=path)
    schema_file.load_content()
    return [schema_file.payload]


def _read_with_load_from_disk(path: Path) -> list[dict[str, Any]]:
    return [schema_file.payload for schema_file in SchemaFile.load_from_disk(paths=[path])]


SCHEMA_READERS = [
    pytest.param(_read_with_load_content, id="load_content"),
    pytest.param(_read_with_load_from_disk, id="load_from_disk"),
]


SchemaReader = Callable[[Path], list[dict[str, Any]]]


@pytest.fixture
def schema_path(tmp_path: Path) -> Path:
    path = tmp_path / "schema.yml"
    path.write_text(SCHEMA_WITH_EMPTY_KEYS, encoding="utf-8")
    return path


def _attributes_by_name(payload: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {attribute["name"]: attribute for attribute in payload["nodes"][0]["attributes"]}


@pytest.mark.parametrize("read", SCHEMA_READERS)
def test_schema_file_leaves_out_empty_parameters(schema_path: Path, read: SchemaReader) -> None:
    attributes = _attributes_by_name(read(schema_path)[0])

    assert attributes["name"] == {"name": "name", "kind": "Text"}


@pytest.mark.parametrize("read", SCHEMA_READERS)
def test_schema_file_leaves_out_empty_key_inside_parameters(schema_path: Path, read: SchemaReader) -> None:
    attributes = _attributes_by_name(read(schema_path)[0])

    assert attributes["serial"]["parameters"] == {"min_length": 3}


@pytest.mark.parametrize("read", SCHEMA_READERS)
def test_schema_file_keeps_written_null_and_empty_string(schema_path: Path, read: SchemaReader) -> None:
    attributes = _attributes_by_name(read(schema_path)[0])

    assert "parameters" in attributes["asset"]
    assert attributes["asset"]["parameters"] is None
    assert attributes["model"]["parameters"] == {"regex": None}
    assert attributes["vendor"] == {
        "name": "vendor",
        "kind": "Text",
        "parameters": {"regex": None},
        "description": "",
    }


@pytest.mark.parametrize("read", SCHEMA_READERS)
def test_schema_file_leaves_out_empty_key_at_top_level_and_in_node(schema_path: Path, read: SchemaReader) -> None:
    payload = read(schema_path)[0]

    assert "generics" not in payload
    assert "description" not in payload["nodes"][0]


def test_schema_file_leaves_out_empty_keys_in_every_document(tmp_path: Path) -> None:
    path = tmp_path / "schema.yml"
    path.write_text(
        """\
---
version: "1.0"
generics:
nodes:
  - name: Device
    namespace: Dcim
    description:
---
version: "1.0"
nodes:
  - name: Rack
    namespace: Dcim
    label:
    description: null
""",
        encoding="utf-8",
    )

    payloads = _read_with_load_from_disk(path)

    assert payloads == [
        {"version": "1.0", "nodes": [{"name": "Device", "namespace": "Dcim"}]},
        {"version": "1.0", "nodes": [{"name": "Rack", "namespace": "Dcim", "description": None}]},
    ]


def test_infrahub_file_reads_empty_key_as_none(tmp_path: Path) -> None:
    path = tmp_path / "objects.yml"
    path.write_text(
        """\
---
apiVersion: infrahub.app/v1
kind: Object
spec:
  kind: DcimDevice
  data:
    - name: device1
      description:
""",
        encoding="utf-8",
    )

    infrahub_file = InfrahubFile(location=path)
    infrahub_file.load_content()
    [infrahub_file_from_disk] = InfrahubFile.load_from_disk(paths=[path])

    for content in (infrahub_file.content, infrahub_file_from_disk.content):
        assert content is not None
        assert content["spec"]["data"] == [{"name": "device1", "description": None}]


@pytest.mark.parametrize(
    "content",
    [
        pytest.param("base: &base {description: , label: Base}\nnode: {<<: *base}\n", id="anchor-before-merge"),
        pytest.param("node: {<<: &base {description: , label: Base}}\n", id="anchor-inside-merge"),
        pytest.param("bases: [&base {description: , label: Base}]\nnode: {<<: *base}\n", id="anchor-inside-list"),
    ],
)
def test_schema_file_leaves_out_empty_keys_merged_from_an_anchor(tmp_path: Path, content: str) -> None:
    path = tmp_path / "schema.yml"
    path.write_text(content, encoding="utf-8")

    schema_file = SchemaFile(location=path)
    schema_file.load_content()

    assert schema_file.content is not None
    assert schema_file.content["node"] == {"label": "Base"}


@dataclass
class MergeKeyCase:
    name: str
    local_value: str
    expected: dict[str, Any]


MERGE_KEY_CASES = [
    MergeKeyCase(
        name="empty-key-takes-the-merged-value",
        local_value="",
        expected={"description": "from base", "label": "Base"},
    ),
    MergeKeyCase(
        name="null-overrides-the-merged-value",
        local_value="null",
        expected={"description": None, "label": "Base"},
    ),
]


@pytest.mark.parametrize("case", [pytest.param(case, id=case.name) for case in MERGE_KEY_CASES])
def test_schema_file_reads_an_empty_key_beside_a_merge_key_as_missing(tmp_path: Path, case: MergeKeyCase) -> None:
    path = tmp_path / "schema.yml"
    path.write_text(
        f"base: &base {{description: from base, label: Base}}\nnode: {{<<: *base, description: {case.local_value}}}\n",
        encoding="utf-8",
    )

    schema_file = SchemaFile(location=path)
    schema_file.load_content()

    assert schema_file.content is not None
    assert schema_file.content["node"] == case.expected


@pytest.mark.parametrize("read", SCHEMA_READERS)
def test_schema_file_leaves_out_empty_keys_in_flow_style(tmp_path: Path, read: SchemaReader) -> None:
    path = tmp_path / "schema.yml"
    path.write_text(
        """\
version: "1.0"
nodes:
  - name: Device
    namespace: Dcim
    attributes:
      - {name: serial, kind: Text, description: , parameters: {regex: , min_length: 3}}
      - {name: asset, kind: Text, parameters: {regex: null}}
""",
        encoding="utf-8",
    )

    attributes = _attributes_by_name(read(path)[0])

    assert attributes["serial"] == {"name": "serial", "kind": "Text", "parameters": {"min_length": 3}}
    assert attributes["asset"] == {"name": "asset", "kind": "Text", "parameters": {"regex": None}}
