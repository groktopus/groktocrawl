"""Exercise actual no-network Docker volumes with synthetic, public data."""
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from m13_live_docker import Window, docker
from m13_execute_live_trial import isolate_allocation

image = 'ghcr.io/groktopus/groktocrawl-agent@sha256:351bc77585cbd65dc3ff91a1b9eabfbeac4b49c30acbd2bd0b85d34f96f9c50c'
owner = 'm13-offline-volume-' + os.environ['GITHUB_RUN_ID']
with TemporaryDirectory() as tmp:
    root=Path(tmp); (root/'cases').mkdir(); (root/'component-proposals').mkdir()
    (root/'launch.json').write_text('{}'); (root/'cases'/'case.json').write_text('{}')
    (root/'component-proposals'/'case.json').write_text('{"synthetic":true}')
    combined=Window(owner,'combined',root); component=Window(owner,'component',root)
    try:
        _, ordinary_keeper=isolate_allocation(combined,image,root,'input')
        _, component_keeper=isolate_allocation(component,image,root,'input')
        docker('exec',ordinary_keeper,'sh','-c','test ! -e /proof/component-proposals')
        docker('cp',str(root/'component-proposals'),f'{component_keeper}:/proof/')
        docker('exec',component_keeper,'sh','-c','test -f /proof/component-proposals/case.json')
        docker('exec',ordinary_keeper,'sh','-c','test ! -e /proof/component-proposals')
    finally:
        try:
            component.resources.close()
        finally:
            combined.resources.close()
print('Real isolated Docker volumes kept component data out of the combined worker.')
