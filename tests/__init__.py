import builtins

from rich import inspect as rinspect
from rich import print as rprint

builtins.rprint = rprint
builtins.rinspect = rinspect
