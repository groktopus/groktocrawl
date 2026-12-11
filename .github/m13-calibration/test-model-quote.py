import json,tempfile
from pathlib import Path
from m13_model_quote import estimate, validate_quotes
with tempfile.TemporaryDirectory() as p:
 root=Path(p); ident='a'*32
 q={'model':{'resolved_model':'resolved','input_usd_per_token':'0.0000001','output_usd_per_token':'0.0000005','basis':'gateway estimate'}}
 (root/f'{ident}.intent.json').write_text(json.dumps({'model':'model'}))
 row={'requested_model':'model','reported_model':'resolved','delivered':True,'upstream_status':200,'input_tokens':1000,'output_tokens':500}
 f=root/f'{ident}.json'; f.write_text(json.dumps(row)); assert estimate(root,q)==350
 q['model']['input_usd_per_token']=q['model']['output_usd_per_token']='0'; assert estimate(root,q)==0
 for key,value in [('reported_model','other'),('input_tokens',None),('delivered',False),('upstream_status',500)]:
  other=dict(row); other[key]=value; f.write_text(json.dumps(other)); assert estimate(root,q) is None
 f.unlink(); assert estimate(root,q) is None
print('Gateway quote estimates preserve zero quotes, missing usage and unverified model identity.')

valid={"a":{"resolved_model":"a","input_usd_per_token":"0","output_usd_per_token":"0","basis":"quote"},"b":{"resolved_model":"b","input_usd_per_token":"1","output_usd_per_token":"1","basis":"quote"}}
validate_quotes(valid,("a","b"))
for required in (("a",), ("a","c")):
 try: validate_quotes(valid,required)
 except ValueError: continue
 raise AssertionError("unbound quote accepted")

with tempfile.TemporaryDirectory() as tmp:
 root=Path(tmp); ident='a'*32; (root/f'{ident}.intent.json').write_text(json.dumps({'model':'model'}))
 f=root/f'{ident}.json'; q['model']['accepted_reported_models']=['model','gateway-fallback']
 for reported in ('model','gateway-fallback'):
  row['reported_model']=reported; f.write_text(json.dumps(row)); assert estimate(root,q)==0
 row['reported_model']='unlisted'; f.write_text(json.dumps(row)); assert estimate(root,q) is None
