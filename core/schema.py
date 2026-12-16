"""Clases auxiliares para definir esquemas por código (JSON Schema / OpenAI Function
Calling).
"""

class Schema:
    class Base:
        def __init__(self, description=None, default=None):
            self._description = description
            self._default = default
            self._optional = False

        def annotate(self, description_or_meta):
            if isinstance(description_or_meta, dict):
                self._description = description_or_meta.get("description")
            else:
                self._description = description_or_meta
            return self

        def default(self, value):
            self._default = value
            return self

        def optional(self):
            self._optional = True
            return self

    class String(Base):
        def __init__(self, description=None, enum=None, default=None):
            super().__init__(description, default)
            self.enum = enum

        def to_json(self):
            res = {"type": "string"}
            if self._description:
                res["description"] = self._description
            if self.enum:
                res["enum"] = self.enum
            if self._default is not None:
                res["default"] = self._default
            return res

        def validate(self, val):
            if not isinstance(val, str):
                raise TypeError(f"Expected string, got {type(val).__name__}")
            if self.enum and val not in self.enum:
                raise ValueError(f"Value '{val}' must be one of {self.enum}")
            return val

    class Integer(Base):
        def __init__(self, description=None, default=None):
            super().__init__(description, default)

        def to_json(self):
            res = {"type": "integer"}
            if self._description:
                res["description"] = self._description
            if self._default is not None:
                res["default"] = self._default
            return res

        def validate(self, val):
            if isinstance(val, float) and val.is_integer():
                val = int(val)
            if not isinstance(val, int) or isinstance(val, bool):
                raise TypeError(f"Expected integer, got {type(val).__name__}")
            return val

    class Number(Base):
        def __init__(self, description=None, default=None):
            super().__init__(description, default)

        def to_json(self):
            res = {"type": "number"}
            if self._description:
                res["description"] = self._description
            if self._default is not None:
                res["default"] = self._default
            return res

        def validate(self, val):
            if not isinstance(val, (int, float)) or isinstance(val, bool):
                raise TypeError(f"Expected number, got {type(val).__name__}")
            return val

    class Boolean(Base):
        def __init__(self, description=None, default=None):
            super().__init__(description, default)

        def to_json(self):
            res = {"type": "boolean"}
            if self._description:
                res["description"] = self._description
            if self._default is not None:
                res["default"] = self._default
            return res

        def validate(self, val):
            if not isinstance(val, bool):
                raise TypeError(f"Expected boolean, got {type(val).__name__}")
            return val

    class Array(Base):
        def __init__(self, items, description=None):
            super().__init__(description)
            self.items = items

        def to_json(self):
            res = {"type": "array"}
            if isinstance(self.items, Schema.Base):
                res["items"] = self.items.to_json()
            elif isinstance(self.items, dict):
                res["items"] = self.items
            if self._description:
                res["description"] = self._description
            return res

        def validate(self, val):
            if not isinstance(val, list):
                raise TypeError(f"Expected array/list, got {type(val).__name__}")
            validated = []
            for item in val:
                if isinstance(self.items, Schema.Base):
                    validated.append(self.items.validate(item))
                else:
                    validated.append(item)
            return validated

    class Struct(Base):
        def __init__(self, properties, description=None):
            super().__init__(description)
            self.properties = properties

        def to_json(self):
            props = {}
            required = []
            for k, schema in self.properties.items():
                props[k] = schema.to_json()
                if not schema._optional:
                    required.append(k)
            res = {"type": "object", "properties": props}
            if required:
                res["required"] = required
            if self._description:
                res["description"] = self._description
            return res

        def validate(self, val):
            if not isinstance(val, dict):
                raise TypeError(f"Expected object/dict, got {type(val).__name__}")
            validated = {}
            for k, schema in self.properties.items():
                if k not in val:
                    if schema._default is not None:
                        validated[k] = schema._default
                    elif schema._optional:
                        continue
                    else:
                        raise ValueError(f"Missing required property: '{k}'")
                else:
                    try:
                        validated[k] = schema.validate(val[k])
                    except Exception as e:
                        raise ValueError(f"Invalid value for '{k}': {str(e)}")
            for k, v in val.items():
                if k not in self.properties:
                    validated[k] = v
            return validated

    @staticmethod
    def mutable(schema_obj):
        return schema_obj


class Tool:
    def __init__(self, id, description, parameters, execute=None, format_validation_error=None):
        self.id = id
        self.description = description
        self.parameters = parameters
        self.execute = execute
        self._format_validation_error = format_validation_error

    def format_validation_error(self, error):
        if self._format_validation_error:
            return self._format_validation_error(error)
        return f"Invalid input for tool {self.id}: {str(error)}"

    def to_json_schema(self):
        return {
            "type": "function",
            "function": {
                "name": self.id,
                "description": self.description,
                "parameters": self.parameters.to_json()
            }
        }
