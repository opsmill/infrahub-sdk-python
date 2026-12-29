from dataclasses import dataclass
from pathlib import Path

import pytest

from infrahub_sdk.exceptions import FileNotValidError, ValidationError
from infrahub_sdk.utils import get_fixtures_dir
from infrahub_sdk.yaml import InfrahubFile, YamlFile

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


def test_load_from_disk_reports_incorrect_encoding_and_reads_the_other_files(tmp_path: Path) -> None:
    latin_1_file = tmp_path / "1_latin.yml"
    latin_1_file.write_bytes("name: café".encode("latin-1"))
    utf_8_file = tmp_path / "2_utf_8.yml"
    utf_8_file.write_text("name: café", encoding="utf-8")

    yaml_files = YamlFile.load_from_disk(paths=[tmp_path])

    assert [(yaml_file.location, yaml_file.valid) for yaml_file in yaml_files] == [
        (latin_1_file, False),
        (utf_8_file, True),
    ]
    assert yaml_files[0].error_message == "Unable to read 1_latin.yml with utf-8 encoding"
    assert yaml_files[1].content == {"name": "café"}


@dataclass
class NotLoadableContentCase:
    name: str
    text: str


NOT_LOADABLE_CONTENT_CASES = [
    NotLoadableContentCase(name="list", text="- red\n- blue\n"),
    NotLoadableContentCase(name="text", text="red\n"),
    NotLoadableContentCase(name="impossible-date", text="kind: Object\nspec:\n  day: 2024-13-45\n"),
]


@pytest.mark.parametrize("case", [pytest.param(tc, id=tc.name) for tc in NOT_LOADABLE_CONTENT_CASES])
def test_load_from_disk_marks_not_loadable_content_as_invalid(case: NotLoadableContentCase, tmp_path: Path) -> None:
    invalid_file = tmp_path / "1_invalid.yml"
    invalid_file.write_text(case.text, encoding="utf-8")
    valid_file = tmp_path / "2_valid.yml"
    valid_file.write_text("kind: Object\n", encoding="utf-8")

    yaml_files = YamlFile.load_from_disk(paths=[tmp_path])

    assert [(yaml_file.location, yaml_file.valid) for yaml_file in yaml_files] == [
        (invalid_file, False),
        (valid_file, True),
    ]
    assert yaml_files[0].error_message == "Invalid YAML/JSON file"


@pytest.mark.parametrize("case", [pytest.param(tc, id=tc.name) for tc in NOT_LOADABLE_CONTENT_CASES])
def test_load_content_marks_not_loadable_content_as_invalid(case: NotLoadableContentCase, tmp_path: Path) -> None:
    location = tmp_path / "invalid.yml"
    location.write_text(case.text, encoding="utf-8")

    yaml_file = YamlFile(location=location)
    yaml_file.load_content()

    assert yaml_file.valid is False
    assert yaml_file.error_message == "Invalid YAML/JSON file"
    assert yaml_file.content is None


def test_read_multiple_files_with_a_list_in_the_first_document(tmp_path: Path) -> None:
    location = tmp_path / "multiple.yml"
    location.write_text("---\n- red\n---\nkind: Object\n", encoding="utf-8")

    yaml_files = YamlFile.load_file_from_disk(path=location)

    assert [(yaml_file.document_position, yaml_file.valid) for yaml_file in yaml_files] == [(1, False), (2, True)]


@dataclass
class DocumentsCase:
    name: str
    text: str
    documents: list[tuple[int | None, bool]]
    """Position and validity of each document."""


DOCUMENTS_CASES = [
    DocumentsCase(
        name="two-documents-without-leading-separator",
        text="kind: Object\n---\nkind: Menu\n",
        documents=[(1, True), (2, True)],
    ),
    DocumentsCase(
        name="two-documents-with-leading-separator",
        text="---\nkind: Object\n---\nkind: Menu\n",
        documents=[(1, True), (2, True)],
    ),
    DocumentsCase(
        name="syntax-error-in-the-second-document",
        text="kind: Object\n---\nkind: [\n",
        documents=[(1, True), (2, False)],
    ),
    DocumentsCase(
        name="impossible-date-in-the-second-document",
        text="kind: Object\n---\nday: 2024-13-45\n",
        documents=[(1, True), (2, False)],
    ),
    DocumentsCase(
        name="empty-second-document",
        text="---\nkind: Object\n---\n",
        documents=[(1, True), (2, False)],
    ),
    DocumentsCase(name="one-document-without-separator", text="kind: Object\n", documents=[(None, True)]),
    DocumentsCase(name="one-document-with-leading-separator", text="---\nkind: Object\n", documents=[(None, True)]),
    DocumentsCase(
        name="separator-text-in-a-block-scalar",
        text="---\nbanner: |\n  ---\n  Welcome\n  ---\n",
        documents=[(None, True)],
    ),
    DocumentsCase(
        name="separator-text-in-comments",
        text="# --- header ---\nkind: Object\n",
        documents=[(None, True)],
    ),
    DocumentsCase(name="json", text='{"kind": "Object"}\n', documents=[(None, True)]),
    DocumentsCase(name="json-with-text-after-the-document", text='{"kind": "Object"}}\n', documents=[(None, False)]),
    DocumentsCase(name="empty-file", text="", documents=[(None, False)]),
    DocumentsCase(name="only-a-separator", text="---\n", documents=[(None, False)]),
]


@pytest.mark.parametrize("case", [pytest.param(tc, id=tc.name) for tc in DOCUMENTS_CASES])
def test_load_file_from_disk_documents(case: DocumentsCase, tmp_path: Path) -> None:
    location = tmp_path / "file.yml"
    location.write_text(case.text, encoding="utf-8")

    yaml_files = YamlFile.load_file_from_disk(path=location)

    assert [(yaml_file.document_position, yaml_file.valid) for yaml_file in yaml_files] == case.documents
    assert {yaml_file.multiple_documents for yaml_file in yaml_files} == {len(case.documents) > 1}
