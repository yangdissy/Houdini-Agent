"""A tiny numeric language for bounded, synthetic grid experiments."""
import ast
import math
import re


def _emit(node):
    # Emit only our own tokens. Never evaluate source or interpolate raw input.
    if isinstance(node, ast.Name) and node.id in ('x', 'z', 'frame', 'gain'):
        return {'x': '@P.x', 'z': '@P.z', 'frame': '@Frame', 'gain': 'gain'}[node.id]
    if isinstance(node, ast.Constant) and type(node.value) in (int, float) and abs(node.value) <= 100:
        return repr(float(node.value))
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.USub):
        return '(-' + _emit(node.operand) + ')'
    ops = {ast.Add: '+', ast.Sub: '-', ast.Mult: '*'}
    if isinstance(node, ast.BinOp) and type(node.op) in ops:
        return '(%s %s %s)' % (_emit(node.left), ops[type(node.op)], _emit(node.right))
    if (isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
            and node.func.id in ('sin', 'cos', 'abs') and len(node.args) == 1 and not node.keywords):
        return node.func.id + '(' + _emit(node.args[0]) + ')'
    raise ValueError('Invalid expression')


def validate(args):
    if set(args) != {'fixture', 'expression', 'target', 'frames', 'gain_max'} or args['fixture'] != 'sop_search':
        raise ValueError('Invalid fields')
    frames = args['frames']
    if (not isinstance(frames, list) or not 1 <= len(frames) <= 3
            or any(type(f) is not int or not 1 <= f <= 10000 for f in frames)
            or len(set(frames)) != len(frames)):
        raise ValueError('Invalid frames')
    for key in ('target', 'gain_max'):
        if type(args[key]) not in (int, float) or not 0.001 <= args[key] <= 100:
            raise ValueError('Invalid bounds')
    source = args['expression']
    if not isinstance(source, str) or not re.fullmatch('[a-z0-9. ()+*-]{1,120}', source):
        raise ValueError('Invalid expression')
    root = ast.parse(source.strip(), mode='eval').body
    if sum(1 for _ in ast.walk(root)) > 40:
        raise ValueError('Expression too complex')
    expression = _emit(root)
    if 'gain' not in expression:
        raise ValueError('Missing gain')
    return expression


def search(target, upper, measure):
    """Refine a bracket from actual cooks, exploring gaps when non-monotone."""
    trials = []
    for _ in range(8):
        if len(trials) < 2:
            gain = float(upper) if trials else 0.0
        else:
            points = sorted((t['gain'], t['peak'] - target) for t in trials)
            spans = list(zip(points, points[1:]))
            (a, lo), (b, hi) = max(spans, key=lambda pair: (
                pair[0][1] * pair[1][1] < 0, pair[1][0] - pair[0][0]))
            gain = a - lo * (b - a) / (hi - lo) if lo * hi < 0 else (a + b) / 2
            if not a < gain < b:
                gain = (a + b) / 2
        values = measure(gain)
        if not values or any(not math.isfinite(v) or v < 0 for v in values):
            raise ValueError('Invalid measurement')
        trials.append(dict(gain=gain, peak=max(values), samples=values))
        if abs(max(values) - target) <= target * 0.01:
            break
    best = min(trials, key=lambda t: abs(t['peak'] - target))
    error = abs(best['peak'] - target)
    return dict(target=target, best=best, error=error, target_met=error <= target * 0.01, trials=trials)


def run(hou, args):
    expression = validate(args)
    geo = hou.node('/obj').createNode('geo')
    grid = geo.createNode('grid')
    grid.parm('rows').set(21)
    grid.parm('cols').set(21)
    wr = geo.createNode('attribwrangle')
    wr.setInput(0, grid)
    wr.addSpareParmTuple(hou.FloatParmTemplate('gain', 'Gain', 1))
    wr.parm('snippet').set('float gain = chf("gain"); @P.y = ' + expression + ';')

    def measure(gain):
        wr.parm('gain').set(gain)
        values = []
        for frame in args['frames']:
            hou.setFrame(frame)
            wr.cook(force=True)
            heights = wr.geometry().pointFloatAttribValues('P')[1::3]
            if wr.errors() or len(heights) != 441 or not all(map(math.isfinite, heights)):
                raise ValueError('Invalid grid')
            values.append(max(map(abs, heights)))
        return values

    result = search(args['target'], args['gain_max'], measure)
    result.update(frames=args['frames'], expression=expression, metric='max_abs_y', tolerance=0.01)
    return result
