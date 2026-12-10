from pricing import discount


def test_discount_basic():
    assert discount(10000, 10) == 9000


def test_discount_bounds():
    try:
        discount(10000, 95)
    except ValueError:
        return
    raise AssertionError("expected ValueError")
