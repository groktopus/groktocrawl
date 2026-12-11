"""Restore the single terminal route46 prefix without replaying any operation."""
import hashlib,io,json,tarfile
from pathlib import PurePosixPath
from m13_live_docker import RESTRICTIONS,docker

LAUNCH='a60a96074c7884c2db77a240f90099899b352da5d2389a5b937cd7377a94a14f'
ARCHIVE='530d79adcb403e05ef67eb004b4dd36a27702768ee5ae611cc42965cc2d4e091'
VOLUME='groktocrawl-m13-route46-prefix-48840713456'

def load_archive(image):
 docker('volume','inspect',VOLUME)
 return docker('run','--rm','--network','none',*RESTRICTIONS,
  '--mount',f'type=volume,source={VOLUME},target=/retained,readonly',
  '--entrypoint','cat',image,'/retained/prefix.tar')

def restore(root,manifest,launch_sha,raw):
 if launch_sha!=LAUNCH or len(raw)>8*1024*1024 or hashlib.sha256(raw).hexdigest()!=ARCHIVE or len(manifest['trials'])!=46:
  raise ValueError('Retained prefix does not match the sealed decision')
 first=manifest['trials'][0]; case=f"{first['case_id']}-{first['repetition']:02d}"
 names=set(); total=0
 with tarfile.open(fileobj=io.BytesIO(raw),mode='r:') as archive:
  members=archive.getmembers()
  for entry in members:
   path=PurePosixPath(entry.name); parts=path.parts
   permitted=(parts in (('trials',),('trial-status',))
      or (len(parts)>=2 and parts[:2]==('trials',case))
      or parts in (('trial-status',f'{case}.intent.json'),('trial-status',f'{case}.result.json')))
   if not parts or path.is_absolute() or '..' in parts or entry.name in names or not (entry.isfile() or entry.isdir()) or not permitted:
    raise ValueError('Unexpected retained prefix member')
   names.add(entry.name); total+=entry.size
  if total>8*1024*1024: raise ValueError('Retained prefix too large')
  archive.extractall(root,filter='data')
 status=root/'trial-status'; trial=root/'trials'/case
 if json.loads((status/f'{case}.intent.json').read_bytes()) != {'trial':case,'launch_sha256':LAUNCH}:
  raise ValueError('Prefix intent differs from sealed launch')
 if json.loads((status/f'{case}.result.json').read_bytes()) != {'trial':case,'outcome':'receipt_collected'}:
  raise ValueError('Prefix does not contain a terminal pair')
 pair=trial/'receipts'/f'deep-{case}'; assignment=json.loads((pair/'assignment.json').read_bytes())
 if any(assignment.get(k)!=v for k,v in {'launch_sha256':LAUNCH,'trial_id':case,'allocation_sha256':first['allocation_sha256'],'candidate_revision':manifest['candidate_revision'],'baseline_revision':manifest['baseline_revision']}.items()):
  raise ValueError('Prefix pair does not match launch')
 if json.loads((pair/'verified.json').read_bytes()) != {'endpoint_revisions_verified':True}:
  raise ValueError('Prefix endpoint verification missing')
 if any(json.loads((pair/f'{arm}.json').read_bytes()).get('status')!='completed' for arm in ('control','treatment')):
  raise ValueError('Prefix pair is not complete')
 return case,trial
