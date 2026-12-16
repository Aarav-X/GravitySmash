from importlib import import_module

from freefall import decide, providers


def test_all_builtin_adapters_have_factories():
    for package, registry in ((providers, providers.VENDORS), (decide, decide.DECIDERS)):
        for module in sorted(set(registry.values())):
            assert callable(import_module(f"{package.__name__}.{module}").create)


def test_nested_spec_preserves_compatible_vendor_and_model_tag():
    decider = decide.get_decider("structured:ollama:vision:latest")
    assert decider.name == "structured:ollama:vision:latest"
