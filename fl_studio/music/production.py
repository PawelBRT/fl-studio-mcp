"""Production preflight and reference research briefs; no DAW/UI calls."""
import math
from pathlib import Path


def positive(value, name, allow_zero=False):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ValueError(name+' must be finite')
    if value < 0 or (value == 0 and not allow_zero): raise ValueError(name+' out of range')
    return value


def preflight(target_bpm, assets, no_desktop=True):
    """Detect known timing prerequisites; musical acceptance is always separate."""
    positive(target_bpm, 'target_bpm')
    seen=set(); findings=[]
    for asset in assets:
        aid=asset['id']
        if aid in seen: raise ValueError('Duplicate asset id: '+aid)
        seen.add(aid)
        if not Path(asset['path']).is_file(): findings.append(dict(asset=aid, code='ASSET_MISSING'))
        kind=asset['kind']; bpm=asset.get('bpm')
        if kind in ('vocal','loop'):
            if bpm is None:
                findings.append(dict(asset=aid, code='SOURCE_TEMPO_UNMEASURED'))
            else:
                positive(bpm, 'asset.bpm')
                if abs(bpm-target_bpm) > .01:
                    # prepared_bpm is a declaration; a processed file and its evidence
                    # must be supplied separately, never inferred from a clip's position.
                    findings.append(dict(asset=aid, code='TEMPO_PREPARATION_REQUIRED',
                                         source_bpm=bpm, target_bpm=target_bpm,
                                         duration_ratio=bpm/target_bpm, tool='audio_prepare'))
        if kind=='vocal':
            anchors=asset.get('anchors',[])
            if len(anchors)<3:
                findings.append(dict(asset=aid, code='VOCAL_PHRASE_ANCHORS_REQUIRED'))
            elif bpm is not None:
                for anchor in anchors:
                    positive(anchor['source_s'],'anchor.source_s',True)
                    positive(anchor['target_beat'],'anchor.target_beat',True)
                offsets=[a['target_beat']*60/target_bpm-a['source_s']*bpm/target_bpm for a in anchors]
                spread=max(offsets)-min(offsets)
                if spread>.03:
                    findings.append(dict(asset=aid, code='NONLINEAR_ALIGNMENT_REQUIRED',
                                         residual_spread_ms=round(spread*1000,2)))
            findings.append(dict(asset=aid, code='VOCAL_HARMONY_REVIEW_REQUIRED'))
    return dict(status='blocked' if findings else 'technical_preflight_passed', findings=findings,
                no_desktop=no_desktop, musical_acceptance='not_assessed',
                note='Input BPM/anchors are declarations, not measured by this tool. Passing does not validate a finished song.')


def reference_research(references):
    seen=set(); reports=[]
    for ref in references:
        rid=ref['id']
        if rid in seen: raise ValueError('Duplicate reference id: '+rid)
        seen.add(rid)
        if ref['end_s']<=ref['start_s']: raise ValueError('Reference end must follow start')
        q=(ref.get('artist','')+' '+ref['title']).strip()
        reports.append(dict(id=rid, excerpt=dict(start_s=ref['start_s'],end_s=ref['end_s']),
                            borrow=ref['borrow'], queries=[q+' official credits producer interview instruments',
                                q+' MIDI score sheet music',q+' production breakdown sound design'],
                            required_evidence=['exact recording/version','timestamped feature description',
                                               'source URL and date','MIDI provenance and accuracy',
                                               'confirmed instrument vs timbre hypothesis'],
                            exact_plugin_identification='not_inferable_from_audio_alone'))
    return dict(status='research_brief', references=reports, web_search_executed=False,
                next='Use browser research, verify sources and inspect MIDI before importing; combine roles, not unexamined whole tracks.')


def harmony_review(notes,chords):
    """Locate sustained non-chord tones for review; never label them musical errors."""
    candidates=[]; overlap_total=0; outside_total=0
    for chord in chords:
        positive(chord['start_beats'],'chord.start_beats',True)
        positive(chord['length_beats'],'chord.length_beats')
    ordered=sorted(chords,key=lambda c:c['start_beats'])
    for a,b in zip(ordered,ordered[1:]):
        if a['start_beats']+a['length_beats']>b['start_beats']+1e-9:
            raise ValueError('Chord windows must not overlap')
    for note in notes:
        start=positive(note['start_beats'],'note.start_beats',True)
        end=start+positive(note['length_beats'],'note.length_beats')
        covered=0
        for chord in ordered:
            left=max(start,chord['start_beats']);right=min(end,chord['start_beats']+chord['length_beats'])
            if right<=left:continue
            duration=right-left;covered+=duration;overlap_total+=duration
            if note['key']%12 not in {k%12 for k in chord['keys']}:
                outside_total+=duration
                if duration>=.5:
                    candidates.append(dict(key=note['key'],start_beats=left,length_beats=duration,
                                           chord=chord.get('name','unnamed'),reason='sustained_non_chord_tone'))
        if covered<end-start-1e-6:
            candidates.append(dict(key=note['key'],start_beats=start,reason='incomplete_chord_coverage'))
    return dict(status='review_required',candidates=candidates,
                non_chord_overlap_fraction=outside_total/overlap_total if overlap_total else None,
                musical_acceptance='not_assessed',
                note='Suspensions, extensions and passing tones can be intentional. Verify transcription and listen; these are review candidates, not automatic errors.')


ASSET_SCHEMA={'type':'object','additionalProperties':False,'required':['id','path','kind'],
    'properties':{'id':{'type':'string','minLength':1},'path':{'type':'string','minLength':1},
        'kind':{'enum':['vocal','loop','one_shot','midi']},'bpm':{'type':'number','exclusiveMinimum':0},
        'anchors':{'type':'array','maxItems':1000,'items':{'type':'object','additionalProperties':False,
            'required':['source_s','target_beat'],'properties':{'source_s':{'type':'number','minimum':0},
                                                              'target_beat':{'type':'number','minimum':0}}}}}}
READ_ONLY={'readOnlyHint':True,'destructiveHint':False,'idempotentHint':True}
PRODUCTION_TOOLS=[
    {'name':'harmony_review','annotations':READ_ONLY,
     'description':'Compare declared/transcribed melody notes with timed chord notes. Flags sustained non-chord tones and coverage gaps for review, without forbidding intentional dissonance. No audio pitch extraction, DAW calls or artistic approval.',
     'inputSchema':{'type':'object','additionalProperties':False,'required':['notes','chords'],
        'properties':{'notes':{'type':'array','minItems':1,'maxItems':20000,'items':{
            'type':'object','additionalProperties':False,'required':['start_beats','length_beats','key'],
            'properties':{'start_beats':{'type':'number','minimum':0},'length_beats':{'type':'number','exclusiveMinimum':0},
                          'key':{'type':'integer','minimum':0,'maximum':127}}}},
            'chords':{'type':'array','minItems':1,'maxItems':2000,'items':{
                'type':'object','additionalProperties':False,'required':['start_beats','length_beats','keys'],
                'properties':{'name':{'type':'string'},'start_beats':{'type':'number','minimum':0},
                    'length_beats':{'type':'number','exclusiveMinimum':0},
                    'keys':{'type':'array','minItems':1,'maxItems':24,'uniqueItems':True,
                            'items':{'type':'integer','minimum':0,'maximum':127}}}}}}}},
    {'name':'production_preflight','annotations':READ_ONLY,
     'description':'Check declared source tempo, files and vocal phrase anchors before arranging. Reports blockers; does not infer chords, stretch audio or approve musical quality.',
     'inputSchema':{'type':'object','additionalProperties':False,'required':['target_bpm','assets'],
        'properties':{'target_bpm':{'type':'number','minimum':20,'maximum':300},
                      'assets':{'type':'array','minItems':1,'maxItems':128,'items':ASSET_SCHEMA},
                      'no_desktop':{'const':True,'default':True}}}},
    {'name':'reference_research_plan','annotations':READ_ONLY,
     'description':'Prepare a sourced research brief for selected excerpts from up to eight references: MIDI/scores, production evidence and timbre hypotheses. This tool does not browse; the calling assistant must perform and document searches.',
     'inputSchema':{'type':'object','additionalProperties':False,'required':['references'],
        'properties':{'references':{'type':'array','minItems':1,'maxItems':8,'items':{
            'type':'object','additionalProperties':False,'required':['id','title','start_s','end_s','borrow'],
            'properties':{'id':{'type':'string','minLength':1},'title':{'type':'string','minLength':1},
                'artist':{'type':'string'},'start_s':{'type':'number','minimum':0},
                'end_s':{'type':'number','exclusiveMinimum':0},
                'borrow':{'type':'array','minItems':1,'uniqueItems':True,
                          'items':{'enum':['groove','bass','harmony','melody','structure','timbre','energy']}}}}}}}}
]

def production_read(tool,args):
    if tool=='harmony_review': return harmony_review(**args)
    if tool=='production_preflight': return preflight(**args)
    if tool=='reference_research_plan': return reference_research(**args)
    raise ValueError('Unknown production read tool')
