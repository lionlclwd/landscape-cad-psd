import numpy as np


def spline_data(knots, closed):
    nodes = np.asarray(knots).reshape(-1, 3, 2)
    other = np.roll(nodes, -1, axis=0)
    if not closed:
        nodes, other = nodes[:-1], other[:-1]
    points = np.concatenate((nodes[:, 2:3], other[:, :2]), axis=1).reshape(-1, 2)
    vector = np.repeat(np.arange(len(nodes) + 1), [4] + [3] * (len(nodes) - 1) + [4])
    return np.vstack([nodes[0, 1], points]), vector
