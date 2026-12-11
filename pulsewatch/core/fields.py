"""Model fields shared across apps."""

import json
from typing import TYPE_CHECKING, Any

from django.db import models

from .encryption import decrypt, encrypt

if TYPE_CHECKING:
    # django-stubs types TextField as str; this field holds JSON values.
    _Base = models.TextField[Any, Any]
else:
    _Base = models.TextField


class EncryptedJSONField(_Base):
    """A JSON value stored as a Fernet token.

    The database only ever sees ciphertext. Values cannot be filtered on, and every save
    produces a different token (Fernet is randomized).
    """

    description = "JSON value encrypted with Fernet"

    def from_db_value(self, value: str | None, expression: Any, connection: Any) -> Any:
        if value is None or value == "":
            return None if value is None else self.get_default()
        return json.loads(decrypt(value))

    def to_python(self, value: Any) -> Any:
        # Strings arrive from fixtures/serialization as stored ciphertext.
        if isinstance(value, str):
            return json.loads(decrypt(value)) if value else self.get_default()
        return value

    def get_prep_value(self, value: Any) -> str | None:
        if value is None:
            return None
        return encrypt(json.dumps(value, sort_keys=True, ensure_ascii=False))

    def value_to_string(self, obj: models.Model) -> str:
        # dumpdata writes ciphertext, never plaintext.
        return self.get_prep_value(self.value_from_object(obj)) or ""
