"""Shared builders for independent core and Plan tool schemas."""


def _function(name, description, parameters):
    return {
        "type": "function",
        "function": {
            "name": name,
            "description": description,
            "parameters": parameters,
        },
    }


def _tool(name, description, properties, required=(), *, additional_properties=None):
    parameters = {"type": "object"}
    if additional_properties is not None:
        parameters["additionalProperties"] = additional_properties
    parameters["properties"] = properties
    parameters["required"] = list(required)
    return _function(name, description, parameters)


def _choice(values, description):
    return {"type": "string", "enum": values, "description": description}


def _string_array(description):
    return {"type": "array", "items": {"type": "string"}, "description": description}


def _string(description):
    return {"type": "string", "description": description}


def _integer(description):
    return {"type": "integer", "description": description}


def _boolean(description):
    return {"type": "boolean", "description": description}
