"""Fixed synthetic SOP tests. No input HIP, arbitrary code, or output destinations."""
import json
import os
from pathlib import Path
import sys


def main():
    import hou
    root = Path(os.environ['HOUDINI_TEST_ROOT']).resolve()
    if Path.cwd().resolve() != root / 'artifacts' or hou.isUIAvailable():
        raise RuntimeError('An isolated hython session is required')
    fixture = sys.argv[1]
    if fixture == 'hda_roundtrip':
        path = str(root / 'artifacts' / 'probe.hda')
        asset = hou.node('/obj').createNode('subnet').createDigitalAsset(
            name='ha_probe::fixture::1.0', hda_file_name=path)
        asset.destroy()
        hou.hda.uninstallFile(path)
        hou.hda.installFile(path)
        definition = hou.hda.definitionsInFile(path)[0]
        instance = hou.node('/obj').createNode(definition.nodeTypeName(), 'check_instance')
        if not instance or instance.type().definition().nodeTypeName() != definition.nodeTypeName():
            raise RuntimeError('Failed HDA reload')
        instance.destroy()
        hou.hda.uninstallFile(path)
        checks = {'instance_recreated': True}
    elif fixture == 'hom_chain':
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        import hom_chain
        checks = hom_chain.run(hou, json.loads(sys.argv[2]))
    elif fixture == 'sop_search':
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        import sop_search
        checks = sop_search.run(hou, json.loads(sys.argv[2]))
    elif fixture == 'vex_points':
        scale = int(sys.argv[2])
        if not 1 <= scale <= 100:
            raise ValueError('Invalid multiplier')
        geo = hou.node('/obj').createNode('geo')
        wr = geo.createNode('attribwrangle')
        wr.setInput(0, geo.createNode('box'))
        code = 'i@probe = @ptnum * %d;' % scale
        wr.parm('snippet').set(code)
        wr.cook(force=True)
        values = [point.attribValue('probe') for point in wr.geometry().points()]
        if wr.errors() or values != [i * scale for i in range(8)]:
            raise RuntimeError('Unexpected VEX output')
        checks = {'snippet': code, 'point_values': values}
    else:
        raise ValueError('Unsupported fixture')
    print('HA_PROBE ' + json.dumps(dict(fixture=fixture, checks=checks,
                                       version=hou.applicationVersionString(), frame=hou.frame())))


if __name__ == '__main__':
    main()
