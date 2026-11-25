"""Runtime compatibility fix for LadybugDB 0.19 numeric batch binding."""

import os
import warnings

import numpy as np


if os.environ.get("CGC_RUNTIME_DB_TYPE", "").casefold() == "ladybugdb":
    try:
        from codegraphcontext.core.database_embedded_kuzu import EmbeddedSessionWrapper
    except ImportError:
        EmbeddedSessionWrapper = None

    if EmbeddedSessionWrapper is not None:
        class _PreparedBindingConnection:
            """Use a fresh prepared statement for numeric list-of-struct batches."""

            def __init__(self, connection):
                self._connection = connection

            def __getattr__(self, name):
                return getattr(self._connection, name)

            @staticmethod
            def _contains_integer(value):
                if isinstance(value, bool):
                    return False
                if isinstance(value, int):
                    return True
                if isinstance(value, dict):
                    return any(_PreparedBindingConnection._contains_integer(v) for v in value.values())
                if isinstance(value, (list, tuple)):
                    return any(_PreparedBindingConnection._contains_integer(v) for v in value)
                return False

            @classmethod
            def _contains_numeric_batch(cls, value):
                if isinstance(value, dict):
                    return any(cls._contains_numeric_batch(v) for v in value.values())
                if isinstance(value, (list, tuple)):
                    if len(value) > 1 and cls._contains_integer(value):
                        return True
                    return any(cls._contains_numeric_batch(v) for v in value)
                return False

            @staticmethod
            def _normalize_line_numbers(value, key=None):
                """Use Ladybug's declared INT16 width for source line fields.

                Ladybug infers a narrow integer type from a Python list of
                structs. If one batch contains lines below 128 and another
                contains larger values, the same struct field can be inferred
                as INT8 and INT16, respectively, and binding fails. The CGC
                schema stores line numbers as INT16, so make that width
                explicit at the Python boundary.
                """
                if isinstance(value, dict):
                    return {
                        child_key: _PreparedBindingConnection._normalize_line_numbers(
                            child, child_key
                        )
                        for child_key, child in value.items()
                    }
                if isinstance(value, list):
                    return [
                        _PreparedBindingConnection._normalize_line_numbers(child, key)
                        for child in value
                    ]
                if isinstance(value, tuple):
                    return tuple(
                        _PreparedBindingConnection._normalize_line_numbers(child, key)
                        for child in value
                    )
                is_line_number = key == "line_number" or (
                    isinstance(key, str) and key.endswith("_line_number")
                )
                if is_line_number and isinstance(value, int) and not isinstance(value, bool):
                    if not -32768 <= value <= 32767:
                        raise OverflowError(
                            f"Source line number {value} exceeds the Ladybug INT16 range"
                        )
                    return np.int16(value)
                return value

            def execute(self, *args, **kwargs):
                query = args[0] if args else kwargs.get("query")
                parameters = args[1] if len(args) > 1 else kwargs.get("parameters")
                if not isinstance(parameters, dict) or not any(
                    self._contains_numeric_batch(value) for value in parameters.values()
                ):
                    return self._connection.execute(*args, **kwargs)

                parameters = self._normalize_line_numbers(parameters)
                if len(args) > 1:
                    args = (args[0], parameters, *args[2:])
                else:
                    kwargs["parameters"] = parameters

                # Ladybug 0.19 can reuse a cached narrow integer type for a later
                # list-of-struct binding. Fresh preparation binds the current batch's
                # actual integer widths, preserving source line numbers.
                with warnings.catch_warnings():
                    warnings.filterwarnings(
                        "ignore",
                        message="The use of separate prepare.*",
                        category=DeprecationWarning,
                    )
                    prepared = self._connection.prepare(query, parameters)
                try:
                    return self._connection.execute(prepared, parameters)
                finally:
                    prepared.close()

        _original_init = EmbeddedSessionWrapper.__init__

        def _init_with_binding_compat(self, *args, **kwargs):
            _original_init(self, *args, **kwargs)
            if getattr(self, "_backend_id", "") == "ladybugdb":
                if not isinstance(self.conn, _PreparedBindingConnection):
                    self.conn = _PreparedBindingConnection(self.conn)

        def _exit_with_binding_compat(self, exc_type, exc_val, exc_tb):
            if self.conn and self._pool is not None:
                connection = getattr(self.conn, "_connection", self.conn)
                self._pool.put(connection)
            return False

        EmbeddedSessionWrapper.__init__ = _init_with_binding_compat
        EmbeddedSessionWrapper.__exit__ = _exit_with_binding_compat
