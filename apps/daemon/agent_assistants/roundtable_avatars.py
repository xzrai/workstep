"""Built-in appearance IDs; selection never changes member execution settings."""
from random import choice
from typing import Literal

AvatarShape = Literal['round-square', 'circle', 'capsule', 'bean', 'egg', 'soft-triangle', 'hexagon', 'soft-shield', 'arch', 'pillow', 'soft-diamond', 'pebble', 'drop', 'bell', 'cloud', 'ticket', 'scallop', 'oval', 'toast', 'soft-star']
AvatarColor = Literal['blue', 'purple', 'coral', 'orange', 'amber', 'green', 'teal', 'pink', 'slate', 'cream']
SHAPES = ('round-square', 'circle', 'capsule', 'bean', 'egg', 'soft-triangle', 'hexagon', 'soft-shield', 'arch', 'pillow', 'soft-diamond', 'pebble', 'drop', 'bell', 'cloud', 'ticket', 'scallop', 'oval', 'toast', 'soft-star')
COLORS = ('blue', 'purple', 'coral', 'orange', 'amber', 'green', 'teal', 'pink', 'slate', 'cream')


def appearance():
    return {"avatar_shape": choice(SHAPES), "avatar_color": choice(COLORS)}


def validate_appearance(changes):
    for field, values in (("avatar_shape", SHAPES), ("avatar_color", COLORS)):
        if field in changes and changes[field] not in values:
            raise ValueError("Unsupported roundtable avatar")
