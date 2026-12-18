import os
from pathlib import Path
from typing import Annotated, Self

from dotenv import dotenv_values
from pydantic import BaseModel, ConfigDict, Field, StringConstraints

#  ██████╗ ██████╗ ███╗   ██╗███████╗██╗ ██████╗
# ██╔════╝██╔═══██╗████╗  ██║██╔════╝██║██╔════╝
# ██║     ██║   ██║██╔██╗ ██║█████╗  ██║██║  ███╗
# ██║     ██║   ██║██║╚██╗██║██╔══╝  ██║██║   ██║
# ╚██████╗╚██████╔╝██║ ╚████║██║     ██║╚██████╔╝
#  ╚═════╝ ╚═════╝ ╚═╝  ╚═══╝╚═╝     ╚═╝ ╚═════╝

Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]


def protected_dotenv() -> dict[str, str | None]:
    """Read .env without interpolation, rejecting insecure POSIX permissions.

    Return an empty dictionary if the file is absent.
    """
    try:
        with Path(".env").open(encoding="utf-8") as file:
            if os.name == "posix" and os.fstat(file.fileno()).st_mode & 0o077:
                raise ValueError(
                    "Permissions de .env trop ouvertes. Executer : chmod 600 .env"
                )
            return dict(dotenv_values(stream=file, interpolate=False))
    except FileNotFoundError:
        return {}


class Config(BaseModel):
    """Define validated search criteria and execution limits."""

    model_config = ConfigDict(extra="forbid", strict=True)

    criteria: list[Text] = Field(min_length=1, max_length=30)
    model: Text = "auto"
    max_searches: int = Field(default=3, ge=1, le=5)
    results_per_search: int = Field(default=5, ge=1, le=10)
    max_model_turns: int = Field(default=6, ge=2, le=12)
    timeout_seconds: int = Field(default=180, ge=30, le=300)

    @classmethod
    def load(cls, path: Path) -> Self:
        """Load and validate configuration from a JSON file."""
        return cls.model_validate_json(path.read_text(encoding="utf-8"))
