"""Conservative H.264 remux / experimental boundary-only transcode.

Only independently decodable, constant-rate, no-reordering sources qualify.
The hybrid MP4 uses in-band parameter sets (avc3); enable it explicitly only
for validation until the target mobile players have been tested.
"""
from __future__ import annotations

import json
import math
import re
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory

from video_worker.encoding import h264_command

FPS = 30


class FastExportError(RuntimeError):
    pass


def _exec(*args):
    try:
        return subprocess.run(args, check=True, capture_output=True, text=True).stdout
    except (OSError, subprocess.CalledProcessError) as exc:
        raise FastExportError(getattr(exc, 'stderr', None) or str(exc)) from exc


def _probe(path, *, packets=False):
    entries = ('stream=codec_name,profile,level,width,height,pix_fmt,has_b_frames,'
               'sample_aspect_ratio,avg_frame_rate,field_order,color_range,color_space,'
               'color_transfer,color_primaries,codec_tag_string,time_base')
    args = ['ffprobe', '-v', 'error', '-select_streams', 'v:0', '-show_streams',
            '-show_entries', entries +
            (':packet=pts,dts,duration,flags,pos,size' if packets else ''), '-of', 'json']
    if packets:
        args.append('-show_packets')
    try:
        data = json.loads(_exec(*args, str(path)))
        return data['streams'][0], data.get('packets', [])
    except (KeyError, IndexError, ValueError) as exc:
        raise FastExportError(f'Invalid video metadata: {path}') from exc


def _signature(stream):
    return tuple(stream.get(k) for k in ('codec_name', 'profile', 'level', 'width', 'height',
        'pix_fmt', 'sample_aspect_ratio', 'field_order', 'color_range', 'color_space',
        'color_transfer', 'color_primaries'))


def _packet_grid(stream, packets):
    from fractions import Fraction
    try:
        tick = Fraction(stream['time_base'])
        if (stream['codec_name'] != 'h264' or stream['pix_fmt'] != 'yuv420p'
                or stream['has_b_frames'] != 0 or not packets
                or Fraction(stream['avg_frame_rate']) != FPS
                or stream['field_order'] not in ('progressive', 'unknown')
                or stream['width'] % 2 or stream['height'] % 2):
            raise FastExportError('Requires progressive, even-sized H.264 at 30 FPS without B frames')
        start = int(packets[0]['pts'])
        if 'K' not in packets[0]['flags']:
            raise FastExportError('Segment does not begin with a keyframe')
        for i, packet in enumerate(packets):
            pts = int(packet['pts'])
            if (pts != int(packet['dts']) or abs((pts-start)*tick - Fraction(i,FPS)) > tick
                    or abs(int(packet['duration'])*tick - Fraction(1,FPS)) > tick
                    or 'D' in packet['flags'] or 'C' in packet['flags']):
                raise FastExportError('Non-contiguous packet timeline')
        return len(packets), start, tick
    except (KeyError, TypeError, ValueError, ZeroDivisionError) as exc:
        raise FastExportError('Missing or invalid packet metadata') from exc


def _annexb_units(path, *, start=None):
    # Inspect only one access unit. ffmpeg converts MP4 length-prefixed NALs to
    # Annex B; for a copied join, require in-band SPS, PPS and IDR.
    cmd = ['ffmpeg', '-v', 'error', '-xerror', '-nostdin']
    if start is not None:
        cmd += ['-ss', f'{start:.6f}']
    cmd += ['-i', str(path), '-map', '0:v:0', '-c:v', 'copy', '-frames:v', '1',
            '-bsf:v', 'h264_mp4toannexb', '-f', 'h264', 'pipe:1']
    try:
        data = subprocess.run(cmd, check=True, capture_output=True).stdout
    except (OSError, subprocess.CalledProcessError) as exc:
        raise FastExportError('Cannot inspect H.264 access unit') from exc
    units = [n.rstrip(b'\x00') for n in re.split(rb'\x00\x00(?:\x00)?\x01', data) if n]
    return units


def _annexb_types(path):
    return {n[0] & 31 for n in _annexb_units(path) if n}


def _parameters(units):
    return frozenset(n for n in units if n and n[0] & 31 in (7,8))


def _frame_index(seconds):
    # Same half-open selection as the normal trim filter, allowing microsecond
    # rounding when manifest timestamps were represented as datetimes.
    return math.ceil(seconds * FPS - 0.0001)


def _quote(path):
    value = str(path.resolve())
    if '\n' in value or '\r' in value:
        raise FastExportError('Invalid concat path')
    return "'" + value.replace("'", "'\\''") + "'"


def export_fast(pieces, destination: Path, encoder: str, *, hybrid=False, expected_seconds=None):
    """Return a validated MP4 or raise FastExportError; never publish partial output."""
    expected = expected_seconds if expected_seconds is not None else sum(p.end-p.start for p in pieces)
    # Require a single continuous selection; catalog checks range coverage first.
    if not pieces or any(a.segment.end != b.segment.start for a,b in zip(pieces,pieces[1:])):
        raise FastExportError('Fast path requires consecutive segments')
    if not hybrid and any(_frame_index(p.start) != 0 or
            _frame_index(p.end) != _frame_index((p.segment.end-p.segment.start).total_seconds())
            for p in pieces):
        raise FastExportError('Partial segment requires exact boundary transcode')
    with TemporaryDirectory(prefix='fast-export-', dir=destination.parent) as tmp:
        work = Path(tmp)
        files = []
        reference = None
        reference_hash = None
        count_total = 0
        did_encode = False
        joins = []
        lengths = []
        partial_indices = []
        for i, piece in enumerate(pieces):
            source = piece.segment.path
            stream, packets = _probe(source, packets=True)
            count, _, _ = _packet_grid(stream, packets)
            signature = _signature(stream)
            units = _annexb_units(source)
            parameters = _parameters(units)
            if reference is None:
                reference, reference_hash = signature, parameters
            if signature != reference or parameters != reference_hash:
                raise FastExportError('Source codec parameters changed')
            if not {5,7,8} <= {n[0] & 31 for n in units if n}:
                raise FastExportError('Source segment is not independently decodable')
            span = (piece.segment.end-piece.segment.start).total_seconds()
            if abs(span-count/FPS) > 0.002:
                raise FastExportError('Manifest duration differs from source frame count')
            start, end = _frame_index(piece.start), _frame_index(piece.end)
            if not 0 <= start < end <= count:
                raise FastExportError('Invalid frame interval')
            partial = start != 0 or end != count
            if partial and (not hybrid or i not in (0,len(pieces)-1)):
                raise FastExportError('Partial segment requires exact boundary transcode')
            output = work / f'part-{i:05d}.mp4'
            if partial:
                did_encode = True
                partial_indices.append(i)
                filters = f'trim=start_frame={start}:end_frame={end},setpts=PTS-STARTPTS,fps=30'
                args = ('ffmpeg','-v','error','-xerror','-nostdin','-y','-i',str(source),
                        '-map','0:v:0','-an','-sn','-dn','-vf',filters,'-c:v','libx264',
                        '-preset','fast','-crf','20','-pix_fmt','yuv420p','-bf','0',
                        '-g','60','-profile:v', {'High':'high','Main':'main','Constrained Baseline':'baseline','Baseline':'baseline'}.get(stream['profile'],'high'),
                        '-level:v',str(stream['level'] if encoder == 'vaapi' else stream['level']/10),'-r','30','-video_track_timescale','90000',str(output))
                _exec(*h264_command(args,encoder))
            else:
                _exec('ffmpeg','-v','error','-xerror','-nostdin','-y','-i',str(source),
                      '-map','0:v:0','-an','-sn','-dn','-c:v','copy','-video_track_timescale','90000',str(output))
            out_stream, out_packets = _probe(output, packets=True)
            out_count, out_start, _ = _packet_grid(out_stream, out_packets)
            if out_count != end-start or out_start != 0:
                raise FastExportError('Output piece has unexpected frames or start timestamp')
            # Allow different SPS/PPS at a hybrid join, but not changes to the
            # externally visible video format. avc3 is required for this case.
            if _signature(out_stream) != reference:
                raise FastExportError('Output piece codec format differs from source')
            if not {5,7,8} <= _annexb_types(output):
                raise FastExportError('Output piece is not independently decodable')
            joins.append(count_total)
            count_total += out_count
            lengths.append(out_count)
            files.append(output)
        if abs(count_total/FPS-expected) > 0.0001:
            raise FastExportError('Selected frame count differs from requested duration')
        manifest = work / 'concat.txt'
        manifest.write_text('ffconcat version 1.0\n'+''.join('file '+_quote(p)+f'\nduration {n/FPS:.6f}\n' for p,n in zip(files,lengths)),encoding='utf-8')
        result = work / 'result.mp4'
        _exec('ffmpeg','-v','error','-xerror','-nostdin','-y','-f','concat','-safe','0',
              '-i',str(manifest),'-map','0:v:0','-an','-c:v','copy','-tag:v',
              'avc3' if did_encode else 'avc1','-video_track_timescale','90000','-movflags','+faststart',str(result))
        out_stream, out_packets = _probe(result, packets=True)
        out_count, out_start, _ = _packet_grid(out_stream,out_packets)
        if out_count != count_total or out_start != 0:
            raise FastExportError('Final frame timeline differs from selection')
        if did_encode and out_stream.get('codec_tag_string') != 'avc3':
            raise FastExportError('Hybrid output lacks avc3 signaling')
        if any('K' not in out_packets[n]['flags'] for n in joins):
            raise FastExportError('Final output lacks keyframes at joins')
        # Check the actual MP4 samples, not just the keyframe flag or a
        # demuxer which could supply SPS/PPS from container extradata.
        if did_encode:
            with result.open('rb') as f:
                for n in joins:
                    packet = out_packets[n]
                    f.seek(int(packet['pos']))
                    data = f.read(int(packet['size']))
                    pos, types = 0, set()
                    while pos+4 <= len(data):
                        length = int.from_bytes(data[pos:pos+4], 'big')
                        pos += 4
                        if length <= 0 or pos+length > len(data):
                            raise FastExportError('Invalid AVC sample')
                        types.add(data[pos] & 31)
                        pos += length
                    if pos != len(data) or not {5,7,8} <= types:
                        raise FastExportError('Missing in-band SPS/PPS/IDR at hybrid join')
            # Decode windows around transitions involving reencoded pieces.
            transition_indices = {j for i in partial_indices for j in (i,i+1)
                                  if 0 < j < len(joins)}
            for n in (joins[j] for j in sorted(transition_indices)):
                _exec('ffmpeg','-v','error','-xerror','-nostdin','-ss',f'{max(0,n/FPS-0.2):.6f}',
                      '-i',str(result),'-map','0:v:0','-t','0.4','-f','null','-')
        result.replace(destination)
    return destination
