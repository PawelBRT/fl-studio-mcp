"""Bounded pitch-preserving tempo preparation with existing FFmpeg, plus WAV slicing; no DAW calls."""
import hashlib
import math
import uuid
from pathlib import Path
import shutil
import subprocess
import tempfile
import os


def positive(value, name, allow_zero=False):
    """Validate a finite number: positive, or zero when allow_zero is set."""
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ValueError(name+' must be finite')
    if value < 0 or (value == 0 and not allow_zero): raise ValueError(name+' out of range')
    return value


def digest(path):
    h=hashlib.sha256()
    with Path(path).open('rb') as f:
        for block in iter(lambda:f.read(1024*1024),b''): h.update(block)
    return h.hexdigest()


def prepare(source,source_bpm,target_bpm,start_s,end_s,output,fade_in_ms=5,fade_out_ms=30):
    import soundfile as sf
    for name,value in [('source_bpm',source_bpm),('target_bpm',target_bpm)]: positive(value,name)
    for name,value in [('start_s',start_s),('fade_in_ms',fade_in_ms),('fade_out_ms',fade_out_ms)]:positive(value,name,True)
    positive(end_s,'end_s')
    if end_s<=start_s or end_s-start_s>120: raise ValueError('Select a fragment of 0..120 seconds')
    if not 20<=source_bpm<=300 or not 20<=target_bpm<=300: raise ValueError('BPM must be 20..300')
    source=Path(source).resolve(strict=True)
    exe=shutil.which('ffmpeg')
    if not exe: raise ValueError('FFmpeg unavailable; no processing attempted')
    info=sf.info(str(source))
    if end_s>info.duration+1/info.samplerate: raise ValueError('Region exceeds source duration')
    duration=(end_s-start_s)*source_bpm/target_bpm
    if duration>240: raise ValueError('Prepared audio exceeds 240 seconds')
    if max(fade_in_ms,fade_out_ms)/1000>duration/2: raise ValueError('Fade too long for fragment')
    before=digest(source)
    speed=target_bpm/source_bpm; tempos=[]
    while speed>2:tempos.append('atempo=2');speed/=2
    while speed<.5:tempos.append('atempo=0.5');speed*=2
    tempos.append(f'atempo={speed:.12g}')
    # atempo may return a slightly different frame count. Make the artifact
    # length explicit; duration verification is not proof of every transient's alignment.
    filters=tempos+[f'apad=whole_dur={duration:.12f}',f'atrim=duration={duration:.12f}']
    if fade_in_ms: filters.append(f'afade=t=in:d={fade_in_ms/1000:.9f}')
    if fade_out_ms: filters.append(f'afade=t=out:st={max(0,duration-fade_out_ms/1000):.9f}:d={fade_out_ms/1000:.9f}')
    output=Path(output)
    destination=output/'prepared.wav'
    if destination.exists():raise FileExistsError('Prepared output already exists')
    output.mkdir(parents=True,exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='.audio-prepare-',dir=output) as tmp:
        staging=Path(tmp)/'prepared.wav'
        args=[exe,'-nostdin','-hide_banner','-loglevel','error','-n','-ss',str(start_s),'-t',str(end_s-start_s),
              '-i',str(source),'-map','0:a:0','-vn','-af',','.join(filters),'-c:a','pcm_s24le',str(staging)]
        result=subprocess.run(args,capture_output=True,timeout=90,creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
        if result.returncode: raise RuntimeError('FFmpeg failed; no output published: '+result.stderr.decode('utf-8','replace')[-500:])
        measured=sf.info(str(staging))
        if abs(measured.frames-round(duration*measured.samplerate))>1:
            raise RuntimeError('Prepared duration failed frame-count verification')
        if digest(source)!=before:raise RuntimeError('Source changed during processing; result not published')
        # Atomic no-overwrite publication; unsupported filesystem means failure, never fallback to replace.
        output_sha=digest(staging)
        os.link(staging,destination)
    return dict(status='prepared',path=str(destination.resolve()),source=str(source),source_sha256=before,
                output_sha256=output_sha,source_bpm=source_bpm,target_bpm=target_bpm,
                source_region_s=[start_s,end_s],expected_duration_s=duration,duration_s=measured.duration,
                method='ffmpeg atempo (pitch-preserving) + explicit length + fades',pitch_shift_semitones=0,
                verification='file_and_duration',musical_acceptance='not_assessed',
                fl_project_changed=False)


def normalize_copy(source, output, peak_dbfs=-1.0):
    """Write a peak-normalised COPY of a short WAV to ``output/normalized.wav`` (never overwrites).

    One constant gain brings the highest absolute sample (over all channels) to ``peak_dbfs``
    (-60..0); no limiting, no filtering, rate and channel count unchanged. 8/16-bit PCM is written as
    24-bit (the gain would otherwise requantise); 24/32-bit PCM and float keep their subtype. The
    source is read-only and re-hashed afterwards. A silent source is refused. Max 120 s.
    """
    import numpy as np
    import soundfile as sf
    if isinstance(peak_dbfs,bool) or not isinstance(peak_dbfs,(int,float)) or not math.isfinite(peak_dbfs)             or not -60<=peak_dbfs<=0:
        raise ValueError('peak_dbfs must be a finite number within -60..0')
    source=Path(source).resolve(strict=True)
    output=Path(output)
    destination=output/'normalized.wav'
    if destination.exists(): raise FileExistsError('Normalized output already exists')
    before=digest(source)
    with sf.SoundFile(str(source)) as src:
        if src.format not in ('WAV','WAVEX','RF64'): raise ValueError('Source must be WAV, WAVEX or RF64.')
        if len(src)<1 or len(src)/src.samplerate>120: raise ValueError('Source must hold 0..120 seconds of audio')
        rate,channels,subtype=src.samplerate,src.channels,src.subtype
        data=src.read(dtype='float64',always_2d=True)
    if not np.isfinite(data).all(): raise ValueError('Source contains non-finite audio samples.')
    peak=float(np.abs(data).max())
    if peak<=0: raise ValueError('Source is silent; nothing to normalise')
    target=10**(peak_dbfs/20)
    gain=target/peak
    out_subtype=subtype if subtype in ('PCM_24','PCM_32','FLOAT','DOUBLE') else 'PCM_24'
    result=np.clip(data*gain,-1.0,1.0)
    output.mkdir(parents=True,exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='.audio-normalize-',dir=output) as tmp:
        staging=Path(tmp)/'normalized.wav'
        sf.write(str(staging),result,rate,subtype=out_subtype,format='WAV')
        check,check_rate=sf.read(str(staging),dtype='float64',always_2d=True)
        if check.shape!=data.shape or check_rate!=rate: raise RuntimeError('Normalised output format/frame count mismatch')
        measured=float(np.abs(check).max())
        measured_db=20*math.log10(measured) if measured>0 else float('-inf')
        if abs(measured_db-peak_dbfs)>0.05: raise RuntimeError('Normalised peak differs from the target by more than 0.05 dB')
        if digest(source)!=before: raise RuntimeError('Source changed during processing; result not published')
        output_sha=digest(staging)
        os.link(staging,destination)  # atomic no-overwrite publication, never a replace fallback
    return dict(status='normalized',path=str(destination.resolve()),source=str(source),source_sha256=before,
                output_sha256=output_sha,peak_before_dbfs=round(20*math.log10(peak),3),peak_after_dbfs=round(measured_db,3),
                gain_db=round(20*math.log10(gain),3),sample_rate=rate,channels=channels,
                subtype_before=subtype,subtype_after=out_subtype,frames=int(data.shape[0]),
                method='one constant gain to the peak target; no limiter, no filter',
                verification='file_and_peak',musical_acceptance='not_assessed',fl_project_changed=False)


AUDIO_PREPARE_TOOL={
    'name':'audio_prepare',
    'description':'Create a NEW 24-bit WAV fragment, adjust constant tempo without intended pitch change, and add fades with existing FFmpeg. Max source fragment 120s/output 240s. Does not align variable-tempo vocals, identify chords, import to FL or guarantee artifact-free sound. Output is in this job artifact folder.',
    'inputSchema':{'type':'object','additionalProperties':False,
        'required':['source','source_bpm','target_bpm','start_s','end_s'],
        'properties':{'source':{'type':'string','minLength':1},
            'source_bpm':{'type':'number','minimum':20,'maximum':300},
            'target_bpm':{'type':'number','minimum':20,'maximum':300},
            'start_s':{'type':'number','minimum':0},'end_s':{'type':'number','exclusiveMinimum':0},
            'fade_in_ms':{'type':'number','minimum':0,'maximum':1000,'default':5},
            'fade_out_ms':{'type':'number','minimum':0,'maximum':1000,'default':30}}},
    'annotations':{'readOnlyHint':False,'destructiveHint':False,'idempotentHint':False}}


def slice_wav(source, regions, output, fade_in_ms=0, fade_out_ms=0):
    """Cut frame-accurate WAV regions into NEW files under output/slices; the source is never modified."""
    args = {'source': source, 'regions': regions, 'fade_in_ms': fade_in_ms, 'fade_out_ms': fade_out_ms}
    output = Path(output)
    output.mkdir(parents=True, exist_ok=True)
    import soundfile as sf
    import shutil
    import math
    import numpy as np
    source = Path(args['source']).resolve(strict=True)
    with sf.SoundFile(str(source)) as src:
        if src.format not in ('WAV', 'WAVEX', 'RF64'):
            raise ValueError('Source must be WAV, WAVEX or RF64.')
        rate, count = src.samplerate, len(src)
        bounds = [(round(x['start_s']*rate), round(x['end_s']*rate)) for x in args['regions']]
        if any(a < 0 or b <= a or b > count for a,b in bounds):
            raise ValueError('Region is empty or outside the source. No slices written.')
        fade_values = [args.get('fade_in_ms', 0), args.get('fade_out_ms', 0)]
        if any(isinstance(v,bool) or not isinstance(v,(int,float)) or not math.isfinite(v)
               or not 0 <= v <= 1000 for v in fade_values):
            raise ValueError('Fade durations must be finite numbers within 0..1000 ms.')
        fades = [round(v*rate/1000) for v in fade_values]
        if any(sum(fades)>b-a for a,b in bounds):
            raise ValueError('Combined fades exceed a slice duration. No slices written.')
        paths = []
        destination = output/'slices'
        if destination.exists():
            raise ValueError('Slice destination exists; refusing to overwrite.')
        staging = output/('.slices-'+uuid.uuid4().hex)
        staging.mkdir()
        try:
            dtype = 'float64' if any(fades) or src.subtype in ('FLOAT','DOUBLE') else 'int32'
            for i, (a,b) in enumerate(bounds):
                name = f'slice_{i+1:03d}.wav'
                src.seek(a)
                with sf.SoundFile(str(staging/name), 'w', samplerate=rate,
                                  channels=src.channels, subtype=src.subtype, format='WAV') as dst:
                    remaining = b-a
                    while remaining:
                        data = src.read(min(remaining,65536), dtype=dtype, always_2d=True)
                        if not len(data):
                            raise RuntimeError('Unexpected end of source.')
                        if not np.isfinite(data).all():
                            raise ValueError('Source contains non-finite audio samples.')
                        if any(fades):
                            positions = np.arange((b-a)-remaining,(b-a)-remaining+len(data))
                            gains = np.ones(len(data))
                            if fades[0]:
                                gains *= np.clip(positions/max(1,fades[0]-1),0,1)
                            if fades[1]:
                                gains *= np.clip(((b-a)-1-positions)/max(1,fades[1]-1),0,1)
                            data *= gains[:,None]
                        dst.write(data)
                        remaining -= len(data)
                with sf.SoundFile(str(staging/name)) as check:
                    if len(check) != b-a or check.subtype != src.subtype:
                        raise RuntimeError('Output format/frame count mismatch.')
                paths.append({'path': str(destination/name), 'start_frame': a, 'end_frame_exclusive': b,
                              'frames': b-a, 'sample_rate': rate, 'subtype':src.subtype})
            staging.rename(destination)
        finally:
            if staging.exists():
                shutil.rmtree(staging)
    return {'source': str(source), 'slices': paths, 'fl_project_changed': False,
            'fade_in_frames':fades[0], 'fade_out_frames':fades[1],
            'fade_curve':'linear' if any(fades) else 'none',
            'note': 'Frame bounds and optional fades only; no transient detection, automatic tail selection or FL import.'}
