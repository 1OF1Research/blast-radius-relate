from checkout import checkout_total


def test_checkout_total():
    # 10000 -10% = 9000; +8.25% tax (825bp) = 9742 (integer floor at each step)
    assert checkout_total(10000, 10, 825) == 9742
