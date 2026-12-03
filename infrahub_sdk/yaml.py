from __future__ import annotations

from enum import Enum
from pathlib import Path
from typing import Any, ClassVar

import yaml
from pydantic import BaseModel, Field
from pydantic import ValidationError as PydanticValidationError
from typing_extensions import Self
from yaml.parser import ParserError

from .exceptions import FileNotValidError, ValidationError
from .utils import read_file


class InfrahubFileApiVersion(str, Enum):
    V1 = "infrahub.app/v1"


class InfrahubFileKind(str, Enum):
    MENU = "Menu"
    OBJECT = "Object"


class InfrahubFileData(BaseModel):
    api_version: InfrahubFileApiVersion = Field(InfrahubFileApiVersion.V1, alias="apiVersion")
    kind: InfrahubFileKind
    spec: dict
    metadata: dict = Field(default_factory=dict)


_NULL_TAG = "tag:yaml.org,2002:null"


def _is_empty_value(node: yaml.Node) -> bool:
    return isinstance(node, yaml.ScalarNode) and node.tag == _NULL_TAG and node.style is None and not node.value


class SchemaLoader(yaml.SafeLoader):
    """Safe loader that leaves out each mapping key written with no value.

    A key with no value then counts as a missing key, so only a written `null` as a mapping value reads as `None`.
    """

    def construct_mapping(self, node: yaml.MappingNode, deep: bool = False) -> dict[Any, Any]:
        # Merge keys copy the entries of a mapping that may not be constructed yet, so filter after merging.
        self.flatten_mapping(node)
        node.value = [(key, value) for key, value in node.value if not _is_empty_value(value)]
        return super().construct_mapping(node, deep=deep)


class LocalFile(BaseModel):
    identifier: str | None = None
    location: Path
    multiple_documents: bool = False
    document_position: int | None = None
    content: dict | None = None
    valid: bool = True
    error_message: str | None = None


class YamlFile(LocalFile):
    yaml_loader: ClassVar[type[yaml.SafeLoader]] = yaml.SafeLoader

    def load_content(self) -> None:
        try:
            self.content = yaml.load(read_file(self.location), Loader=self.yaml_loader)  # noqa: S506
        except FileNotValidError as exc:
            self.error_message = exc.message
            self.valid = False
            return

        except yaml.YAMLError:
            self.error_message = "Invalid YAML/JSON file"
            self.valid = False
            return

        if not self.content:
            self.error_message = "Empty YAML/JSON file"
            self.valid = False

    def validate_content(self) -> None:
        pass

    @classmethod
    def init(cls, location: Path, multiple_documents: bool, content: dict | None) -> Self:
        if not content:
            return cls._file_is_empty(path=location, has_multiple_document=multiple_documents)

        return cls(location=location, multiple_documents=multiple_documents, content=content)

    @classmethod
    def _file_is_empty(cls, path: Path, has_multiple_document: bool) -> Self:
        return cls(
            location=path, multiple_documents=has_multiple_document, error_message="Invalid YAML/JSON file", valid=False
        )

    @classmethod
    def _file_is_invalid(cls, path: Path, has_multiple_document: bool) -> Self:
        return cls(
            location=path,
            multiple_documents=has_multiple_document,
            error_message="Invalid YAML/JSON file",
            valid=False,
        )

    @classmethod
    def load_file_from_disk(cls, path: Path) -> list[Self]:
        yaml_files: list[Self] = []

        try:
            file_content = read_file(path)

            has_multiple_document = bool(file_content.count("---") > 1)

            if has_multiple_document:
                yaml_files.extend(
                    cls.init(location=path, multiple_documents=has_multiple_document, content=content)
                    for content in yaml.load_all(file_content, Loader=cls.yaml_loader)
                )

            else:
                yaml_files.append(
                    cls.init(
                        location=path,
                        multiple_documents=has_multiple_document,
                        content=yaml.load(file_content, Loader=cls.yaml_loader),  # noqa: S506
                    )
                )

        except FileNotValidError as exc:
            yaml_files.append(
                cls(location=path, multiple_documents=has_multiple_document, error_message=exc.message, valid=False)
            )
        except (yaml.YAMLError, ParserError):
            yaml_files.append(cls._file_is_invalid(path, has_multiple_document))

        if has_multiple_document:
            for idx, file in enumerate(yaml_files):
                file.document_position = idx + 1

        return yaml_files

    @classmethod
    def load_from_disk(cls, paths: list[Path]) -> list[Self]:
        yaml_files: list[Self] = []
        file_extensions = {".yaml", ".yml", ".json"}  # FIXME: .json is not a YAML file, should be removed

        for file_path in paths:
            if not file_path.exists():
                # Check if the provided path exists, relevant for the first call coming from the user
                raise FileNotValidError(name=str(file_path), message=f"{file_path} does not exist!")
            if file_path.is_file():
                if file_path.suffix in file_extensions:
                    yaml_files.extend(cls.load_file_from_disk(path=file_path))
                # else: silently skip files with unrelevant extensions (e.g. .md, .py...)
            elif file_path.is_dir():
                # Introduce recursion to handle sub-folders
                sub_paths = [Path(sub_file_path) for sub_file_path in file_path.glob("*")]
                sub_paths = sorted(sub_paths, key=lambda p: p.name)
                yaml_files.extend(cls.load_from_disk(paths=sub_paths))
            # else: skip non-file, non-dir (e.g., symlink...)

        return yaml_files


class InfrahubFile(YamlFile):
    _data: InfrahubFileData | None = None

    @property
    def data(self) -> InfrahubFileData:
        if not self._data:
            raise ValueError("_data hasn't been initialized yet")
        return self._data

    @property
    def version(self) -> InfrahubFileApiVersion:
        return self.data.api_version

    @property
    def kind(self) -> InfrahubFileKind:
        return self.data.kind

    def validate_content(self) -> None:
        if not self.content:
            raise ValueError("Content hasn't been loaded yet")
        try:
            self._data = InfrahubFileData.model_validate(self.content)
        except PydanticValidationError as exc:
            raise self._content_error(exc) from exc

    def _content_error(self, exc: PydanticValidationError) -> ValidationError:
        """Describe each pydantic error on one line, as `path | reason, received value (type)`."""
        messages = []
        for error in exc.errors():
            message = error["msg"]
            if error["type"] != "missing" and isinstance(error.get("input"), (str, int, float, bool)):
                message += f", received {error['input']!r}"
            message += f" ({error['type']})"
            if error["loc"]:
                message = f"{'/'.join(str(item) for item in error['loc'])} | {message}"
            messages.append(message)
        return ValidationError(identifier=str(self.location), messages=messages)


class SchemaFile(YamlFile):
    yaml_loader: ClassVar[type[yaml.SafeLoader]] = SchemaLoader

    @property
    def payload(self) -> dict[str, Any]:
        return self.content or {}
