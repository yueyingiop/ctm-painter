"""Minecraft sprite strips and tick-accurate synchronization of frame sequences."""
from __future__ import annotations

from dataclasses import dataclass, field
from math import ceil, lcm
from typing import Callable

from PIL import Image

from .project import MAX_PROJECT_BYTES, Project

MAX_TIMELINE_STEPS = 32_768
MAX_SPRITE_SIDE = 16_384
Timeline = list[tuple[int, int]]


@dataclass
class Sprite:
    frames: list[Image.Image]
    timeline: Timeline = field(default_factory=list)

    @property
    def first(self) -> Image.Image:
        return self.frames[0]

    def strip(self) -> Image.Image:
        if len(self.frames) == 1:
            return self.first
        width, height = self.first.size
        columns = ceil(len(self.frames) / (MAX_SPRITE_SIDE // height))
        rows = ceil(len(self.frames) / columns)
        result = Image.new("RGBA", (width * columns, height * rows))
        for i, frame in enumerate(self.frames):
            result.paste(frame, (i % columns * width, i // columns * height))
        return result

    def mcmeta(self) -> dict:
        if not self.timeline:
            return {}
        width, height = self.first.size
        return {"animation": {"width": width, "height": height,
                              "frames": [{"index": index, "time": ticks} for index, ticks in self.timeline]}}


def compose_sprite(size: tuple[int, int], tracks: list[Timeline],
                   render: Callable[[tuple[int, ...]], Image.Image]) -> Sprite:
    """Combine independently repeating tracks at frame boundaries, without expanding ticks."""
    if not any(tracks):
        return Sprite([render((0,) * len(tracks))])
    moving = [i for i, track in enumerate(tracks) if len(track) > 1]
    if not moving:
        time = next(track[0][1] for track in tracks if track)
        frames = tuple(track[0][0] if track else 0 for track in tracks)
        return Sprite([render(frames)], [(0, time)])
    period = lcm(*(sum(ticks for _, ticks in tracks[i]) for i in moving))
    indices = [0] * len(tracks)
    ends = {i: tracks[i][0][1] for i in moving}
    start = 0
    images: list[Image.Image] = []
    timeline: Timeline = []
    rendered: dict[tuple[int, ...], int] = {}
    width, height = size
    max_frames = min(MAX_PROJECT_BYTES // (width * height * 4),
                     (MAX_SPRITE_SIDE // width) * (MAX_SPRITE_SIDE // height))
    while start < period:
        end = min(ends.values())
        frame = tuple(track[indices[i]][0] if track else 0 for i, track in enumerate(tracks))
        if len(timeline) >= MAX_TIMELINE_STEPS or (frame not in rendered and len(images) >= max_frames):
            raise ValueError("合成后的动画过长或图集过大。请缩短动画，或让同时播放的动画使用相同的循环总时长。")
        if frame not in rendered:
            rendered[frame] = len(images)
            images.append(render(frame))
        timeline.append((rendered[frame], end - start))
        for i, time in ends.items():
            if end == time:
                indices[i] = (indices[i] + 1) % len(tracks[i])
                ends[i] += tracks[i][indices[i]][1]
        start = end
    return Sprite(images, timeline)


def texture_sprite(project: Project, mask: int, group_id: str) -> Sprite:
    source, _ = project.rules.resolve(mask)
    base = project.frame_layers("base", group_id) if project.group_uses_base(group_id) else []
    texture = project.frame_layers(str(source), group_id)
    tracks = [[(i, layer.ticks) for i, layer in enumerate(layers)] for layers in (base, texture)]
    return compose_sprite((project.size, project.size), tracks,
                          lambda indices: project.render(mask, group_id, base_frame=indices[0], texture_frame=indices[1]))


def base_sprite(project: Project, group_id: str) -> Sprite:
    track = [(i, layer.ticks) for i, layer in enumerate(project.frame_layers("base", group_id))]
    return compose_sprite((project.size, project.size), [track],
                          lambda indices: project.composite("base", group_id=group_id, frame=indices[0]))
