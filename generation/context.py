"""Model lookup helpers shared by emitters and the stub pass."""

from kernel.consistency.naming import normalize


def model_of(ctx, entity_ref):
    """The data model for an entity name, matched leniently, or None."""
    if not entity_ref:
        return None
    wanted = normalize(entity_ref)
    for model in ctx["models"]:
        if normalize(model["name"]) == wanted:
            return model
    return None


def primary_key_of(ctx, entity):
    """The mapping's primary key, else the model's, else `id`."""
    mapping = ctx["mappings"].get(normalize(entity or ""))
    if isinstance(mapping, dict) and mapping.get("primary_key"):
        return mapping["primary_key"]
    model = model_of(ctx, entity)
    if model:
        for field in model.get("fields") or []:
            if isinstance(field, dict) and field.get("primary_key") and field.get("name"):
                return field["name"]
    return "id"
