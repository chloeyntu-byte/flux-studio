"""Register synthetic models for UI tests: the core answers rule questions only for registered structures."""
import backend


def register(definitions):
    """Register those not already there (built-in packs); returns the call that removes them again."""
    added = []
    for name, definition in definitions.items():
        if name != 'differential_inductor' and backend._model_source(name) is None:
            backend.register_model(definition, lambda parameters, layers, technology, variant: dict(
                ok=False, errors=[], warnings=[], parameters=parameters, geometry={}))
            added.append(name)
    return lambda: [backend.unregister_model(name) for name in added]
