import csv
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

from pydantic import BaseModel, ValidationError, field_validator


class Task(BaseModel):
    id: int
    system_prompt: str
    user_prompt: str
    expected_response: str

    # Optional: turn empty CSV cells into None before type validation
    @field_validator("*", mode="before")
    @classmethod
    def empty_to_none(cls, value: Any) -> Any:
        if value == "":
            return None
        return value


"""LoadData class to load data from a CSV file and convert it into a list of Task objects."""


class LoadData(BaseModel):
    @classmethod
    def from_csv(cls, file_path: str | Path) -> list[Task]:
        task_list: list[Task] = []
        errors: list[str] = []
        file_path = Path(file_path)

        try:
            with file_path.open(newline="", encoding="utf-8") as csv_file:
                reader = csv.DictReader(csv_file, skipinitialspace=True)
                if reader.fieldnames is None:
                    raise ValueError(
                        f"Task CSV is empty or has no header: {file_path}"
                    )

                missing_columns: list[str] = []
                for column_name in Task.model_fields:
                    if column_name not in reader.fieldnames:
                        missing_columns.append(column_name)

                if missing_columns:
                    columns = ", ".join(sorted(missing_columns))
                    raise ValueError(
                        f"Task CSV is missing required columns ({columns}): {file_path}"
                    )

                for line_no, row in enumerate(reader, start=2):
                    if None in row:
                        errors.append(f"Row {line_no}: too many CSV columns")
                        continue
                    try:
                        task_list.append(Task.model_validate(row))
                    except ValidationError as error:
                        errors.append(f"Row {line_no}: {error}")
        except csv.Error as error:
            raise ValueError(
                f"Malformed task CSV {file_path}: {error}"
            ) from error

        if errors:
            raise ValueError(
                f"Invalid rows in task CSV {file_path}:\n" + "\n".join(errors)
            )
        if not task_list:
            raise ValueError(f"Task CSV contains no task rows: {file_path}")

        return task_list


class ID(BaseModel):
    @staticmethod
    def create_run_id() -> str:
        timestamp = datetime.now(UTC).strftime("%Y-%m-%dT%H-%M-%S.%fZ")
        return f"{timestamp}_{uuid4()}"
