from aiogram.filters import Command as _AiogramCommand


def Command(*values, **kwargs):
    """Case-insensitive Aiogram Command filter so capitalized mobile commands still trigger."""
    kwargs.setdefault("ignore_case", True)
    return _AiogramCommand(*values, **kwargs)
