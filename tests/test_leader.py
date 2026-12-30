import asyncio

import leader
from leader import LeaderElector
from tests.fakes import FakeKube


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


async def test_first_candidate_takes_the_lease():
    kube, clock = FakeKube(), Clock()
    a = LeaderElector(kube, 'lock', 'a', clock)
    assert await a.try_acquire()
    assert await a.try_acquire()  # renewing


async def test_standby_waits_while_the_leader_renews():
    kube, clock = FakeKube(), Clock()
    a = LeaderElector(kube, 'lock', 'a', clock)
    b = LeaderElector(kube, 'lock', 'b', clock)
    assert await a.try_acquire()
    for _ in range(10):
        clock.now += leader.LEASE_DURATION / 2
        assert await a.try_acquire()
        assert not await b.try_acquire()
    assert b.holder == 'a'


async def test_standby_takes_over_once_the_lease_expires():
    kube, clock = FakeKube(), Clock()
    a = LeaderElector(kube, 'lock', 'a', clock)
    b = LeaderElector(kube, 'lock', 'b', clock)
    assert await a.try_acquire()
    assert not await b.try_acquire()  # b starts timing the lease from here
    clock.now += leader.LEASE_DURATION - 1
    assert not await b.try_acquire()
    clock.now += 2
    assert await b.try_acquire()
    lease = kube.objects['/apis/coordination.k8s.io/v1/namespaces/don-ju/leases/lock']
    assert lease['spec']['holderIdentity'] == 'b'
    assert lease['spec']['leaseTransitions'] == 1


async def test_release_hands_over_immediately():
    kube, clock = FakeKube(), Clock()
    a = LeaderElector(kube, 'lock', 'a', clock)
    b = LeaderElector(kube, 'lock', 'b', clock)
    assert await a.try_acquire()
    assert not await b.try_acquire()
    await a.release()
    assert await b.try_acquire()


async def test_api_errors_count_as_not_leading():
    kube, clock = FakeKube(), Clock()
    a = LeaderElector(kube, 'lock', 'a', clock)
    kube.fail = True
    assert not await a.try_acquire()


async def test_handover_waits_until_the_standby_is_ready(monkeypatch):
    monkeypatch.setattr(leader, 'HANDOVER_POLL', 0.001)
    monkeypatch.setattr(leader, 'RETRY_PERIOD', 0.001)
    kube = FakeKube()
    events = []
    warm = asyncio.Event()

    async def warm_up():
        events.append('warming')
        await warm.wait()
        events.append('warm')

    a = LeaderElector(kube, 'lock', 'a')
    b = LeaderElector(kube, 'lock', 'b', on_handover=warm_up)
    assert await a.try_acquire()
    hold = asyncio.create_task(a.hold())
    acquire = asyncio.create_task(b.acquire())
    await asyncio.sleep(0.02)
    assert events == []  # nothing happens until the leader asks

    offer = asyncio.create_task(a.offer_handover(timeout=5))
    await asyncio.sleep(0.05)
    assert events == ['warming'] and not offer.done() and not acquire.done()
    warm.set()
    assert await offer
    assert events == ['warming', 'warm']
    assert not acquire.done()  # the leader still has the lease

    hold.cancel()
    while a.holder == 'a' and not acquire.done():
        await a.release()
        await asyncio.sleep(0.005)
    await asyncio.wait_for(acquire, 1)
    lease = kube.objects['/apis/coordination.k8s.io/v1/namespaces/don-ju/leases/lock']
    assert lease['spec']['holderIdentity'] == 'b'
    assert not lease['metadata'].get('annotations')


async def test_handover_gives_up_without_a_ready_standby(monkeypatch):
    monkeypatch.setattr(leader, 'HANDOVER_POLL', 0.001)
    kube = FakeKube()

    async def broken():
        raise RuntimeError('no login')

    a = LeaderElector(kube, 'lock', 'a')
    b = LeaderElector(kube, 'lock', 'b', on_handover=broken)
    assert await a.try_acquire()
    assert not await a.offer_handover(timeout=0.02)
    for _ in range(3):
        assert not await b.try_acquire()
        await asyncio.sleep(0)
    assert not await a.offer_handover(timeout=0.02)
    kube.fail = True
    assert not await a.offer_handover(timeout=0.02)
