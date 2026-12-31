"""Bounded checks of the fragmented MOV subset produced by the recorder."""
import os
import struct
from typing import NamedTuple

from mp4_coverage import Reader, clock_fields, identity, video_clock


class FormatBoundary(Exception):
    """The controller must journal a split before copying the next stream."""

    def __init__(self, index):
        super().__init__("Recording format changed at segment %d" % index)
        self.index = index


class Layout(NamedTuple):
    description: tuple
    frames: int
    payload: int


def _description(reader, movie):
    tracks = {}
    for track in reader.boxes(movie.payload, movie.end):
        if track.tag != b'trak':
            continue
        fields = reader.children(track, b'tkhd', b'mdia')
        ident, = clock_fields(reader, fields[b'tkhd'], ((12, '>I'), (20, '>I')))
        media = reader.children(fields[b'mdia'], b'mdhd', b'minf')
        scale, = clock_fields(reader, media[b'mdhd'], ((12, '>I'), (20, '>I')))
        table = reader.children(media[b'minf'], b'stbl')[b'stbl']
        entry = reader.fields(reader.children(table, b'stsd')[b'stsd'])
        if entry[4:8] != b'\x00\x00\x00\x01' or ident in tracks:
            raise ValueError('ambiguous native track')
        tracks[ident] = (scale, entry)
    # A camera can lose its microphone or change codec between the probe
    # and the recorder connection. Preserve those segments too. Their
    # different description still forces a split before the next format.
    kinds = [entry[12:16] for _, entry in tracks.values()]
    if kinds not in ([b'avc1'], [b'avc1', b'alaw'], [b'avc1', b'ulaw'], [b'avc1', b'mp4a']):
        raise ValueError('unexpected native recording format')
    return tuple(tracks.items())


def layout(path, *, native=True):
    """Read box headers, never sample data. A readable duration can be a prefix.

    Validate the entire box list, count video samples and measure the combined
    media bytes. With FFmpeg concat auto-conversion off, stream copy must keep
    both totals. This also detects an omitted audio stream or a lost tail.
    """
    with path.open('rb') as stream:
        info = os.fstat(stream.fileno())
        reader = Reader(stream)
        # Completed clips can span 30 minutes. Keep the ordinary segment
        # parser's tighter limits and avoid per-frame allocation here.
        reader.boxes_left = 131072
        frames = payload = 0
        description = None
        try:
            for box in reader.boxes(0, info.st_size):
                if box.tag == b'moov':
                    if description is not None:
                        raise ValueError('duplicate movie header')
                    if native:
                        description = _description(reader, box)
                        video_id = description[0][0]
                    else:
                        # MP4 concat may insert parameter sets. Count video
                        # samples without imposing the native MOV codec list.
                        video_id = video_clock(reader, box, True)[0]
                        description = ()
                elif box.tag == b'mdat':
                    payload += box.end - box.payload
                elif box.tag == b'moof' and description is not None:
                    for track in reader.boxes(box.payload, box.end):
                        if track.tag != b'traf':
                            continue
                        boxes = reader.boxes(track.payload, track.end)
                        header = next(boxes)
                        if header.tag != b'tfhd':
                            raise ValueError('missing fragment header')
                        ident, = struct.unpack_from('>I', reader.fields(header, 8), 4)
                        if ident == video_id:
                            for run in boxes:
                                if run.tag == b'trun':
                                    frames += struct.unpack_from('>I', reader.fields(run, 8), 4)[0]
        except (KeyError, StopIteration, struct.error) as error:
            raise ValueError('invalid native recording') from error
        if (not frames or not payload or description is None
                or identity(info) != identity(os.fstat(stream.fileno()))
                or identity(info) != identity(path.lstat())):
            raise ValueError('incomplete or changed native recording')
        return Layout(description, frames, payload)


def expected_content(parts):
    description = None
    frames = payload = 0
    for index, path in enumerate(parts):
        current = layout(path)
        if description is not None and description != current.description:
            raise FormatBoundary(index)
        description = current.description
        frames += current.frames
        payload += current.payload
    return frames, payload
