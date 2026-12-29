"""Create the ordered business workflow without generating Python."""

from .bootstrap import business_tasks
from .control import blocks, walk
from .naming import name_stages
from .transform import translate_block


def normalize(tasks, names):
    tree = blocks(business_tasks(tasks))
    steps = translate_block(tree)
    name_stages(list(walk(steps)), names)
    return steps
