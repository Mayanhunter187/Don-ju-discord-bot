"""Leader election on a Kubernetes Lease, so only one replica talks to Discord.

Works like client-go's leader election: a standby takes the lease once the
holder has gone LEASE_DURATION without renewing it, timed on the standby's own
clock. A leader that shuts down cleanly releases the lease so a standby can
take over straight away.
"""
import asyncio
import logging
import time
from datetime import datetime, UTC

import aiohttp

import metrics

log = logging.getLogger(__name__)

# A standby takes over this long after the leader stops renewing. Kept well
# above the multi-second etcd stalls seen on the cluster's disks.
LEASE_DURATION = 30
# The leader steps down if it can't renew for this long, before anyone else
# could have taken the lease
RENEW_DEADLINE = 20
RETRY_PERIOD = 2

# A leader that is shutting down asks for a handover with an annotation on the
# lease. The standby gets ready while the leader still plays, then names itself
# as the successor, and only then does the leader release the lease.
HANDOVER = 'don-ju/handover'
SUCCESSOR = 'don-ju/successor'
HANDOVER_POLL = 0.25
# Give up waiting for a standby after this long. Must fit in the pod's
# termination grace period with time left to shut down.
HANDOVER_TIMEOUT = 20


def _now():
    return datetime.now(UTC).strftime('%Y-%m-%dT%H:%M:%S.%fZ')


class LeaderElector:
    def __init__(self, kube, name, identity, clock=time.monotonic, on_handover=None):
        self.kube = kube
        self.clock = clock
        self.name = name
        self.identity = identity
        self.collection = f'/apis/coordination.k8s.io/v1/namespaces/{kube.namespace}/leases'
        self.path = f'{self.collection}/{name}'
        self.holder = None
        self.observed = None  # (resourceVersion, monotonic time it was first seen)
        self.on_handover = on_handover  # async function that gets a standby ready to lead
        self.preparing = None  # the task running it

    async def try_acquire(self):
        """Take or renew the lease. Returns True if we hold it afterwards."""
        try:
            status, lease = await self.kube.request('GET', self.path)
            if status == 404:
                now = _now()
                status, _ = await self.kube.request('POST', self.collection, {
                    'apiVersion': 'coordination.k8s.io/v1',
                    'kind': 'Lease',
                    'metadata': {'name': self.name},
                    'spec': {
                        'holderIdentity': self.identity,
                        'leaseDurationSeconds': LEASE_DURATION,
                        'acquireTime': now,
                        'renewTime': now,
                        'leaseTransitions': 0,
                    },
                })
                self.holder = self.identity if status == 201 else None
                return status == 201
            if status != 200:
                log.warning(f"Lease read failed: HTTP {status}")
                return False

            spec = lease.get('spec') or {}
            self.holder = spec.get('holderIdentity') or ''
            version = lease['metadata']['resourceVersion']
            if self.observed is None or self.observed[0] != version:
                self.observed = (version, self.clock())

            if self.holder and self.holder != self.identity:
                duration = spec.get('leaseDurationSeconds') or LEASE_DURATION
                if self.clock() - self.observed[1] < duration:
                    await self._prepare(lease)
                    return False
                log.warning(f"Lease held by {self.holder} has expired")
            now = _now()
            if self.holder != self.identity:
                spec['acquireTime'] = now
                spec['leaseTransitions'] = (spec.get('leaseTransitions') or 0) + 1
                self._clear_handover(lease)
            spec.update(holderIdentity=self.identity, leaseDurationSeconds=LEASE_DURATION, renewTime=now)
            lease['spec'] = spec
            # The resourceVersion in metadata makes this fail with 409 if anyone
            # else changed the lease since we read it
            status, updated = await self.kube.request('PUT', self.path, lease)
            if status == 200:
                self.holder = self.identity
                self.observed = (updated['metadata']['resourceVersion'], self.clock())
                return True
            return False
        except (TimeoutError, aiohttp.ClientError, OSError) as e:
            metrics.LEASE_ERRORS.inc()
            log.warning(f"Lease request failed: {e!r}")
            return False

    async def acquire(self):
        """Wait until we are the leader."""
        while not await self.try_acquire():
            await asyncio.sleep(HANDOVER_POLL if self.preparing else RETRY_PERIOD)

    @staticmethod
    def _clear_handover(lease):
        annotations = lease['metadata'].get('annotations') or {}
        annotations.pop(HANDOVER, None)
        annotations.pop(SUCCESSOR, None)

    async def _prepare(self, lease):
        """As a standby: get ready when the leader asks for a handover, then say so."""
        annotations = lease['metadata'].get('annotations') or {}
        if self.on_handover is None or annotations.get(HANDOVER) != self.holder:
            return
        if self.preparing is None:
            log.info(f"{self.holder} is handing over, getting ready")
            self.preparing = asyncio.create_task(self.on_handover())
        elif self.preparing.done() and not annotations.get(SUCCESSOR):
            if self.preparing.cancelled() or self.preparing.exception():
                return  # the leader stops waiting after HANDOVER_TIMEOUT
            annotations[SUCCESSOR] = self.identity
            # A conflict with the leader's renewal is retried on the next poll
            await self.kube.request('PUT', self.path, lease)

    async def offer_handover(self, timeout=HANDOVER_TIMEOUT):
        """As the leader: ask a standby to get ready. True once one is.

        hold() has to keep running meanwhile, so the lease doesn't expire.
        """
        try:
            async with asyncio.timeout(timeout):
                while True:
                    try:
                        status, lease = await self.kube.request('GET', self.path)
                        if status == 200:
                            if (lease.get('spec') or {}).get('holderIdentity') != self.identity:
                                return False
                            annotations = lease['metadata'].setdefault('annotations', {})
                            if annotations.get(SUCCESSOR):
                                return True
                            if annotations.get(HANDOVER) != self.identity:
                                annotations[HANDOVER] = self.identity
                                await self.kube.request('PUT', self.path, lease)
                    except (TimeoutError, aiohttp.ClientError, OSError) as e:
                        log.warning(f"Handover request failed: {e!r}")
                    await asyncio.sleep(HANDOVER_POLL)
        except TimeoutError:
            return False

    async def hold(self):
        """Keep renewing the lease. Returns once leadership is lost."""
        last_renewed = self.clock()
        while True:
            await asyncio.sleep(RETRY_PERIOD)
            if await self.try_acquire():
                last_renewed = self.clock()
            elif self.holder and self.holder != self.identity:
                log.warning(f"Lost the lease to {self.holder}")
                return
            elif self.clock() - last_renewed > RENEW_DEADLINE:
                log.warning("Could not renew the lease in time")
                return

    async def release(self):
        """Give up the lease so a standby can take over immediately."""
        try:
            status, lease = await self.kube.request('GET', self.path)
            if status != 200 or (lease.get('spec') or {}).get('holderIdentity') != self.identity:
                return
            lease['spec'].update(holderIdentity='', leaseDurationSeconds=1, renewTime=_now())
            self._clear_handover(lease)
            await self.kube.request('PUT', self.path, lease)
            log.info("Released the lease")
        except (TimeoutError, aiohttp.ClientError, OSError) as e:
            log.warning(f"Lease release failed: {e!r}")
