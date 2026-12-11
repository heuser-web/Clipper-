"""Editing passes that run before the encode: silence/filler cuts and face-tracked reframing.

Both are pure planning steps. They return data (kept time spans, a crop path) that the render
stage turns into one ffmpeg filtergraph, so they can be tested without ffmpeg.
"""

from .cuts import TimeMap, plan_cuts
from .reframe import FacePath, crop_x_expr, plan_face_path

__all__ = ["FacePath", "TimeMap", "crop_x_expr", "plan_cuts", "plan_face_path"]
