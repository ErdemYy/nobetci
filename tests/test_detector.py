import numpy as np

from app.detection.person_detector import Detection, draw_detections, parse_boxes


def test_parse_filters_class_and_threshold():
    xyxy = [[0, 0, 10, 10], [5, 5, 20, 20], [1, 1, 3, 3], [2, 2, 8, 8]]
    conf = [0.9, 0.49, 0.95, 0.5]
    cls = [0, 0, 2, 0]  # 2 = car
    out = parse_boxes(xyxy, conf, cls, 0.5)
    assert [d.confidence for d in out] == [0.9, 0.5]  # 0.50 esikte dahil, azalan sirali
    assert len(out) == 2


def test_parse_empty():
    assert parse_boxes([], [], [], 0.5) == []


def test_parse_rounds_coordinates():
    d = parse_boxes([[1.4, 2.6, 10.5, 20.2]], [0.77], [0], 0.5)[0]
    assert (d.x1, d.y1, d.x2, d.y2) == (1, 3, 10, 20)


def test_draw_does_not_mutate_and_draws():
    frame = np.zeros((100, 100, 3), dtype=np.uint8)
    out = draw_detections(frame, [Detection(10, 20, 60, 80, 0.88)])
    assert frame.sum() == 0 and out.sum() > 0
