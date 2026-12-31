"""Fast offline contracts for the independent commerce egress candidate."""
import importlib.util
import json
from pathlib import Path
import sys
import tempfile
import time
import types
import unittest
from unittest.mock import Mock, call, patch

ROOT = Path(__file__).resolve().parents[1]
SERVICE = ROOT / "services/commerce-proxy"
spec = importlib.util.spec_from_file_location("commerce_gateway", SERVICE / "gateway.py")
gateway = importlib.util.module_from_spec(spec)
spec.loader.exec_module(gateway)
manage_spec = importlib.util.spec_from_file_location('commerce_manage', SERVICE / 'manage.py')
manage = importlib.util.module_from_spec(manage_spec)
manage_spec.loader.exec_module(manage)


class _Reply:
    def __init__(self):
        self.rcode = None
        self.answer = []

    def set_rcode(self, code):
        self.rcode = code

    def to_wire(self):
        return b"reply"


class _Question:
    def __init__(self, name, rdtype):
        self.name = name
        self.rdtype = rdtype


class _Row:
    def __init__(self, value, ttl=60):
        self.value, self.ttl = value, ttl

    def __str__(self):
        return self.value


class _RRSet:
    def __init__(self, rdtype, *rows, name="api.dropi.co."):
        self.rdtype, self._rows, self.name = rdtype, rows, name
        self.ttl = min(row.ttl for row in rows)

    def __iter__(self):
        return iter(self._rows)


class _Answer:
    def __init__(self, *rrsets):
        self.answer = list(rrsets)


class _Response:
    def __init__(self, rcode=0, answer=()):
        self._rcode, self.answer = rcode, list(answer)

    def rcode(self):
        return self._rcode


class _StopLoop(Exception):
    pass


class _Clock:
    def __init__(self, stop_after):
        self.now, self.sleeps, self.stop_after = 0.0, [], stop_after

    def monotonic(self):
        return self.now

    def sleep(self, seconds):
        self.sleeps.append(seconds)
        self.now += seconds
        if len(self.sleeps) == self.stop_after:
            raise _StopLoop()


def fake_dns(questions, replies, from_wire=None):
    """Minimal dns package so gateway DNS code runs without dnspython."""
    if isinstance(questions, _Question):
        questions = [questions]
    dns = types.ModuleType("dns")
    message = types.ModuleType("dns.message")
    def make_response(query):
        reply = _Reply()
        replies.append(reply)
        return reply
    message.from_wire = from_wire or (
        lambda data: types.SimpleNamespace(question=list(questions)))
    message.make_response = make_response
    rcode = types.ModuleType("dns.rcode")
    rcode.REFUSED, rcode.SERVFAIL = "REFUSED", "SERVFAIL"
    rdatatype = types.ModuleType("dns.rdatatype")
    rdatatype.A, rdatatype.AAAA = "A", "AAAA"
    rdatatype.CNAME, rdatatype.PTR = "CNAME", "PTR"
    rrset = types.ModuleType("dns.rrset")
    rrset.from_text = lambda *arguments: arguments
    dns.message, dns.rcode, dns.rdatatype, dns.rrset = message, rcode, rdatatype, rrset
    return {"dns": dns, "dns.message": message, "dns.rcode": rcode,
            "dns.rdatatype": rdatatype, "dns.rrset": rrset}


class CommerceProxyTests(unittest.TestCase):
    def test_dns_bind_failure_closes_socket(self):
        sock = Mock()
        sock.bind.side_effect = OSError("fixture")
        with patch.object(gateway.socket, "socket", return_value=sock):
            with self.assertRaises(OSError):
                gateway.bind_dns()
        sock.close.assert_called_once()

    def test_dns_worker_does_not_refresh_if_listener_bind_fails(self):
        # faulthandler.register/SIGUSR1 are POSIX-only diagnostics.
        with patch.object(gateway, "bind_dns", side_effect=OSError("fixture")), \
             patch.object(gateway, "refresh") as refresh, \
             patch("faulthandler.register", create=True), \
             patch.object(gateway.signal, "SIGUSR1", 10, create=True):
            with self.assertRaises(OSError):
                gateway.dns_worker()
            refresh.assert_not_called()

    def test_listener_exit_clears_health_and_terminates(self):
        with patch.object(gateway, "serve_dns", side_effect=OSError("fixture")), \
             patch.object(gateway, "clear_addresses") as clear, \
             patch.object(gateway, "health") as health, \
             patch.object(gateway.os, "_exit", side_effect=SystemExit(1)) as terminate:
            with self.assertRaises(SystemExit):
                gateway.supervised_dns(Mock())
            self.assertEqual(clear.call_args_list,
                             [call(host) for host in gateway.ALL_HOSTS])
            health.assert_called_once_with(False)
            terminate.assert_called_once_with(1)

    def test_install_readiness_waits_and_rechecks_health(self):
        states = [{"State": {"Running": True, "Health": {"Status": "starting"}}},
                  {"State": {"Running": True, "Health": {"Status": "healthy"}}}]
        with patch.object(manage, "inspect", side_effect=states), \
             patch.object(manage.time, "sleep") as sleep, patch.object(manage, "docker") as docker:
            manage.wait_gateway_ready("fixture")
            sleep.assert_called_once_with(1)
            self.assertEqual(docker.call_count, 2)
            self.assertEqual(docker.call_args.args[-1], "--health")

    def test_unhealthy_gateway_times_out_without_exec(self):
        with patch.object(manage, "inspect", return_value={"State": {"Running": True, "Health": {"Status": "unhealthy"}}}), \
             patch.object(manage, "docker") as docker:
            with self.assertRaisesRegex(RuntimeError, "readiness timeout"):
                manage.wait_gateway_ready("fixture", timeout=0)
            docker.assert_not_called()

    def test_service_restart_preserves_wordpress_network(self):
        unit = (SERVICE / "bakata-commerce-proxy.service").read_text()
        self.assertIn("PartOf=docker.service", unit)
        self.assertIn("After=docker.service network-online.target", unit)
        self.assertIn("--no-build --pull never --exit-code-from gateway", unit)
        self.assertIn("ExecStop=/usr/bin/docker compose -f compose.yaml stop gateway", unit)
        self.assertNotIn("compose -f compose.yaml down", unit)
        self.assertIn("Restart=always", unit)

    def test_only_public_ipv4(self):
        for value in ["127.0.0.1", "169.254.169.254", "10.1.2.3", "172.20.0.2",
                      "192.168.1.1", "100.64.0.1", "224.0.0.1", "::1", "2606:4700::1111"]:
            with self.subTest(address=value):
                self.assertFalse(gateway.public_ipv4(value))
        self.assertTrue(gateway.public_ipv4("1.1.1.1"))
        self.assertTrue(gateway.public_ipv4("8.8.8.8"))

    def test_answer_ttl_uses_chain_minimum_and_clamps(self):
        cases = [
            (_Answer(_RRSet("CNAME", _Row("alias", 10)),
                     _RRSet("A", _Row("1.1.1.1", 300))), 10),
            (_Answer(_RRSet("A", _Row("1.1.1.1", 600))), gateway.MAX_TTL),
            (_Answer(_RRSet("A", _Row("1.1.1.1", 120))), 120),
        ]
        for answer, expected in cases:
            with self.subTest(expected=expected):
                self.assertEqual(gateway.answer_ttl(answer), expected)
        with self.assertRaises(ValueError):
            gateway.answer_ttl(_Answer(_RRSet("A", _Row("1.1.1.1", 0))))

    def test_a_records_follows_cname_chain_from_host(self):
        mercado = "api.mercadopago.com."
        elb = "lb-tl-api-segmented-1.example.elb.amazonaws.com."
        with patch.dict(sys.modules, fake_dns([], [])):
            answer = _Answer(
                _RRSet("CNAME", _Row("lb.example."),
                       name=mercado.upper().rstrip(".")),
                _RRSet("CNAME", _Row(elb), name="lb.example."),
                _RRSet("A", _Row("1.1.1.1"), _Row("8.8.8.8"), name=elb))
            self.assertEqual(gateway.a_records(answer, mercado),
                             ("1.1.1.1", "8.8.8.8"))
            # Dropi publishes A directly, without a chain.
            dropi = gateway.REQUIRED_PROVIDER
            direct = _Answer(_RRSet("A", _Row("9.9.9.9"), _Row("1.0.0.1"),
                                    name=dropi.upper().rstrip(".")))
            self.assertEqual(gateway.a_records(direct, dropi),
                             ("9.9.9.9", "1.0.0.1"))
            self.assertEqual(gateway.a_records(
                _Answer(_RRSet("AAAA", _Row("::1"), name=mercado)), mercado), ())

    def a_records_rejected(self, answer, host):
        with patch.dict(sys.modules, fake_dns([], [])):
            with self.assertRaises(ValueError):
                gateway.a_records(answer, host)

    def test_a_records_rejects_unreachable_owners(self):
        mercado = "api.mercadopago.com."
        for owner in ["cdn.example.", "api.dropi.co.evil."]:
            with self.subTest(owner=owner):
                self.a_records_rejected(
                    _Answer(_RRSet("A", _Row("1.1.1.1"), name=owner)), mercado)
        # A divergent chain is only reachable from its own starting owner.
        self.a_records_rejected(
            _Answer(_RRSet("CNAME", _Row("other.example."),
                           name="unrelated.example."),
                    _RRSet("A", _Row("1.1.1.1"), name="other.example.")), mercado)

    def test_a_records_broken_and_cyclic_chains(self):
        mercado = "api.mercadopago.com."
        with patch.dict(sys.modules, fake_dns([], [])):
            self.assertEqual(gateway.a_records(
                _Answer(_RRSet("CNAME", _Row("missing.example."), name=mercado)),
                mercado), ())
        self.a_records_rejected(
            _Answer(_RRSet("CNAME", _Row("a.example."), name=mercado),
                    _RRSet("CNAME", _Row(mercado), name="a.example.")), mercado)
        self.a_records_rejected(
            _Answer(_RRSet("CNAME", _Row(mercado), name=mercado)), mercado)
        self.a_records_rejected(
            _Answer(_RRSet("CNAME", _Row("a.example."), name=mercado),
                    _RRSet("CNAME", _Row("b.example."), name=mercado)), mercado)
        names = [f"h{index}.example." for index in range(gateway.MAX_CNAME_HOPS + 2)]
        self.a_records_rejected(
            _Answer(*[_RRSet("CNAME", _Row(target), name=owner) for owner, target
                      in zip([mercado] + names, names)]), mercado)

    def test_refresh_host_accepts_mercado_cname_chain(self):
        dropi, mercado = gateway.HOSTS[:2]
        elb = "lb-tl-api-segmented-1.example.elb.amazonaws.com."
        answer = _Answer(_RRSet("CNAME", _Row(elb), name=mercado),
                         _RRSet("A", _Row("1.1.1.1"), _Row("8.8.8.8"), name=elb))
        dropi_snapshot = (("9.9.9.9",), time.monotonic() + 60)
        with patch.dict(sys.modules, fake_dns([], [])), \
             patch.dict(gateway.SNAPSHOTS,
                        {dropi: dropi_snapshot, mercado: ((), 0.0)}, clear=True), \
             patch.object(gateway, "resolve_once", return_value=answer), \
             patch.object(gateway, "nft") as nft, \
             patch.object(gateway, "print"):
            gateway.refresh_host(mercado)
            self.assertEqual(gateway.SNAPSHOTS[dropi], dropi_snapshot)
            self.assertEqual(gateway.SNAPSHOTS[mercado][0], ("1.1.1.1", "8.8.8.8"))
        self.assertIn(f"add element inet commerce {gateway.PROVIDERS[mercado]}",
                      nft.call_args.args[0])

    def test_atomic_set_update_per_provider(self):
        for host in gateway.HOSTS:
            with self.subTest(host=host), patch.object(gateway, "nft") as nft:
                gateway.replace_addresses(host, ["1.1.1.1", "1.0.0.1"], 10)
                transaction = nft.call_args.args[0]
                name = gateway.PROVIDERS[host]
                self.assertIn(f"flush set inet commerce {name}\nadd element", transaction)
                self.assertIn("timeout 10s", transaction)
                self.assertEqual(nft.call_count, 1)

    def test_provider_sets_do_not_share_updates(self):
        dropi, mercado = gateway.HOSTS[:2]
        with patch.object(gateway, "nft") as nft:
            gateway.replace_addresses(dropi, ["1.1.1.1"], 10)
            gateway.replace_addresses(mercado, ["8.8.8.8"], 10)
            first, second = (item.args[0] for item in nft.call_args_list)
            self.assertIn(gateway.PROVIDERS[dropi], first)
            self.assertNotIn(gateway.PROVIDERS[mercado], first)
            self.assertIn(gateway.PROVIDERS[mercado], second)
            self.assertNotIn(gateway.PROVIDERS[dropi], second)

    def test_replace_addresses_boundaries(self):
        host = gateway.HOSTS[0]
        addresses = [f"11.0.0.{index}" for index in range(1, 33)]
        with patch.object(gateway, "nft") as nft:
            gateway.replace_addresses(host, ["1.1.1.1"], 1)
            self.assertIn("timeout 1s", nft.call_args.args[0])
            gateway.replace_addresses(host, ["1.1.1.1"], gateway.MAX_TTL)
            self.assertIn("timeout 300s", nft.call_args.args[0])
            nft.reset_mock()
            gateway.replace_addresses(host, addresses, 10)
            self.assertEqual(nft.call_args.args[0].count(" timeout 10s"), 32)
            with self.assertRaises(ValueError):
                gateway.replace_addresses(host, addresses + ["11.0.1.1"], 10)
            nft.assert_called_once()
            nft.reset_mock()
            gateway.replace_addresses(host, ["1.1.1.1", "1.1.1.1"], 10)
            self.assertEqual(nft.call_args.args[0].count("1.1.1.1"), 1)
            for ttl in [True, 1.0]:
                with self.subTest(ttl=ttl), self.assertRaises(ValueError):
                    gateway.replace_addresses(host, ["1.1.1.1"], ttl)

    def test_clear_addresses_only_touches_given_provider(self):
        for host in gateway.HOSTS:
            with self.subTest(host=host), patch.object(gateway, "nft") as nft:
                gateway.clear_addresses(host)
                nft.assert_called_once_with(
                    f"flush set inet commerce {gateway.PROVIDERS[host]}\n")

    def test_private_mixed_answer_denied_without_update(self):
        for host in gateway.HOSTS:
            with self.subTest(host=host), patch.object(gateway, "nft") as nft:
                for addresses in [[], ["1.1.1.1", "127.0.0.1"], ["::1"]]:
                    with self.assertRaises(ValueError):
                        gateway.replace_addresses(host, addresses, 10)
                nft.assert_not_called()

    def resolver(self, udp):
        dns = types.ModuleType("dns")
        message = types.ModuleType("dns.message")
        message.make_query = lambda host, rdtype, **options: (host, rdtype, options)
        query = types.ModuleType("dns.query")
        query.udp = udp
        dns.message, dns.query = message, query
        return patch.dict(sys.modules, {"dns": dns, "dns.message": message,
                                        "dns.query": query})

    def test_resolve_once_fails_closed(self):
        host = gateway.HOSTS[0]
        seen = {}
        def udp(query, server, **options):
            seen.update(options, server=server)
            return _Response(0, [object()])
        with self.resolver(udp):
            self.assertIsInstance(gateway.resolve_once(host), _Response)
        self.assertEqual(seen["server"], "127.0.0.1")
        self.assertEqual(seen["port"], 5353)
        self.assertTrue(seen["raise_on_truncation"])
        def truncated(query, server, **options):
            raise TimeoutError("truncated answer")
        with self.resolver(truncated):
            with self.assertRaises(TimeoutError):
                gateway.resolve_once(host)
        for response in [_Response(3, [object()]), _Response(2, [object()]),
                         _Response(0, [])]:
            with self.subTest(rcode=response.rcode(), answer=response.answer), \
                 self.resolver(lambda *arguments, response=response, **options: response):
                with self.assertRaises(ValueError):
                    gateway.resolve_once(host)

    def test_invalid_ttl_and_unknown_provider_denied(self):
        with patch.object(gateway, "nft") as nft:
            for ttl in [0, -1, gateway.MAX_TTL + 1]:
                with self.assertRaises(ValueError):
                    gateway.replace_addresses(gateway.HOSTS[0], ["1.1.1.1"], ttl)
            with self.assertRaises(ValueError):
                gateway.replace_addresses("third-party.invalid.", ["1.1.1.1"], 10)
            nft.assert_not_called()

    def test_exact_provider_names_only(self):
        self.assertEqual(set(gateway.HOSTS),
                         {"api.dropi.co.", "api.mercadopago.com.", "graph.facebook.com.",
                          "lookaside.fbsbx.com."})
        for host in gateway.HOSTS:
            self.assertEqual(gateway.provider_for(host.upper()), host)
        for name in ["api.dropi.co.evil.", "sub.api.dropi.co.",
                     "api.mercadopago.com.evil.", "mercadopago.com.",
                     "fbsbx.com.", "scontent.fbsbx.com.", "lookaside.fbsbx.com.evil.",
                     "example.invalid."]:
            with self.subTest(name=name):
                self.assertIsNone(gateway.provider_for(name))

    def serve(self, question, snapshots):
        replies = []
        sock = Mock()
        sock.recvfrom.side_effect = [(b"query", ("peer", 1)), StopIteration]
        with patch.dict(sys.modules, fake_dns(question, replies)), \
             patch.dict(gateway.SNAPSHOTS, snapshots, clear=True):
            with self.assertRaises(StopIteration):
                gateway.serve_dns(sock)
        sock.sendto.assert_called_once_with(b"reply", ("peer", 1))
        return replies[0]

    def test_dns_refuses_third_party_and_unapproved_types(self):
        dropi, mercado = gateway.HOSTS[:2]
        future = time.monotonic() + 60
        snapshots = {dropi: (("1.1.1.1",), future),
                     mercado: (("8.8.8.8",), future)}
        reply = self.serve(_Question("third-party.invalid.", "A"), snapshots)
        self.assertEqual(reply.rcode, "REFUSED")
        self.assertEqual(reply.answer, [])
        reply = self.serve(_Question(dropi, "AAAA"), snapshots)
        self.assertIsNone(reply.rcode)
        self.assertEqual(reply.answer, [])
        reply = self.serve(_Question(dropi, "TXT"), snapshots)
        self.assertEqual(reply.rcode, "REFUSED")
        reply = self.serve(_Question(dropi, "PTR"), snapshots)
        self.assertEqual(reply.rcode, "REFUSED")

    def test_dns_refuses_multiple_questions(self):
        dropi, mercado = gateway.HOSTS[:2]
        future = time.monotonic() + 60
        replies = []
        sock = Mock()
        sock.recvfrom.side_effect = [(b"query", ("peer", 1)), StopIteration]
        questions = [_Question(dropi, "A"), _Question(mercado, "A")]
        with patch.dict(sys.modules, fake_dns(questions, replies)), \
             patch.dict(gateway.SNAPSHOTS,
                        {dropi: (("1.1.1.1",), future),
                         mercado: (("8.8.8.8",), future)}, clear=True):
            with self.assertRaises(StopIteration):
                gateway.serve_dns(sock)
        self.assertEqual(replies[0].rcode, "REFUSED")
        sock.sendto.assert_called_once_with(b"reply", ("peer", 1))

    def test_dns_malformed_wire_sends_nothing_and_continues(self):
        host = gateway.HOSTS[0]
        replies = []
        modules = fake_dns([_Question(host, "A")], replies)
        good_from_wire = modules["dns.message"].from_wire
        seen = []
        def from_wire(data):
            seen.append(data)
            if data == b"malformed":
                raise ValueError("malformed")
            return good_from_wire(data)
        modules["dns.message"].from_wire = from_wire
        sock = Mock()
        sock.recvfrom.side_effect = [(b"malformed", ("peer", 1)),
                                     (b"query", ("peer", 1)), StopIteration]
        with patch.dict(sys.modules, modules), \
             patch.dict(gateway.SNAPSHOTS,
                        {host: (("1.1.1.1",), time.monotonic() + 60)},
                        clear=True):
            with self.assertRaises(StopIteration):
                gateway.serve_dns(sock)
        self.assertEqual(seen, [b"malformed", b"query"])
        self.assertEqual(len(replies), 1)
        sock.sendto.assert_called_once_with(b"reply", ("peer", 1))

    def test_dns_provider_down_or_expired_does_not_affect_other(self):
        dropi, mercado = gateway.HOSTS[:2]
        future = time.monotonic() + 60
        for failed_host, healthy_host in [(dropi, mercado), (mercado, dropi)]:
            for failed in [((), 0.0), (("1.1.1.1",), 0.0)]:
                with self.subTest(host=failed_host, failed=failed):
                    snapshots = {failed_host: failed,
                                 healthy_host: (("8.8.8.8",), future)}
                    reply = self.serve(_Question(failed_host, "A"), snapshots)
                    self.assertEqual(reply.rcode, "SERVFAIL")
                    reply = self.serve(_Question(healthy_host, "A"), snapshots)
                    self.assertIsNone(reply.rcode)
                    self.assertEqual(reply.answer[0][0], healthy_host)
                    self.assertEqual(reply.answer[0][-1], "8.8.8.8")

    def test_one_provider_failure_keeps_other_fresh(self):
        dropi, mercado = gateway.HOSTS[:2]
        def resolve(host):
            if host == dropi:
                raise OSError("fixture")
            return object()
        snapshots = {dropi: (("1.1.1.1",), time.monotonic() + 60),
                     mercado: (("8.8.8.8",), time.monotonic() + 60)}
        with patch.dict(gateway.SNAPSHOTS, snapshots, clear=True), \
             patch.object(gateway, "resolve_once", side_effect=resolve), \
             patch.object(gateway, "a_records", return_value=("8.8.8.8",)), \
             patch.object(gateway, "answer_ttl", return_value=30), \
             patch.object(gateway, "replace_addresses") as replace, \
             patch.object(gateway, "clear_addresses") as clear, \
             patch.object(gateway, "print"):
            gateway.refresh_host(dropi)
            self.assertEqual(gateway.SNAPSHOTS[dropi], ((), 0.0))
            self.assertTrue(gateway.SNAPSHOTS[mercado][0])
            gateway.refresh_host(mercado)
            clear.assert_called_once_with(dropi)
            replace.assert_called_once_with(mercado, ("8.8.8.8",), 30)
            self.assertGreater(gateway.SNAPSHOTS[mercado][1], time.monotonic())

    def test_refresh_host_rejects_bad_answer_without_touching_other(self):
        dropi, mercado = gateway.HOSTS[:2]
        other = (("8.8.8.8",), time.monotonic() + 60)
        answers = [
            _Answer(_RRSet("A", _Row("1.1.1.1", 60), _Row("127.0.0.1", 60),
                           name=dropi)),
            _Answer(_RRSet("A", _Row("1.1.1.1", 60), name=mercado)),
            _Answer(_RRSet("AAAA", _Row("::1", 60), name=dropi)),
        ]
        for answer in answers:
            with self.subTest(answer=answer), \
                 patch.dict(sys.modules, fake_dns([], [])), \
                 patch.dict(gateway.SNAPSHOTS, {dropi: ((), 0.0), mercado: other},
                            clear=True), \
                 patch.object(gateway, "resolve_once", return_value=answer), \
                 patch.object(gateway, "nft") as nft, \
                 patch.object(gateway, "print"):
                gateway.refresh_host(dropi)
                self.assertEqual(gateway.SNAPSHOTS[dropi], ((), 0.0))
                self.assertEqual(gateway.SNAPSHOTS[mercado], other)
                nft.assert_called_once_with(
                    f"flush set inet commerce {gateway.PROVIDERS[dropi]}\n")

    def test_mercado_failure_clears_its_set_but_dropi_stays_healthy(self):
        dropi, mercado = gateway.HOSTS[:2]
        def resolve(host):
            if host == mercado:
                raise OSError("fixture")
            return object()
        snapshots = {dropi: (("1.1.1.1",), time.monotonic() + 60),
                     mercado: (("8.8.8.8",), time.monotonic() + 60)}
        with patch.dict(gateway.SNAPSHOTS, snapshots, clear=True), \
             patch.object(gateway, "resolve_once", side_effect=resolve), \
             patch.object(gateway, "a_records", return_value=("1.1.1.1",)), \
             patch.object(gateway, "answer_ttl", return_value=30), \
             patch.object(gateway, "replace_addresses"), \
             patch.object(gateway, "clear_addresses") as clear, \
             patch.object(gateway, "health") as health, \
             patch.object(gateway, "print"):
            gateway.refresh_host(mercado)
            self.assertEqual(gateway.SNAPSHOTS[mercado], ((), 0.0))
            self.assertTrue(gateway.SNAPSHOTS[dropi][0])
            self.assertTrue(gateway.publish_health())
            clear.assert_called_once_with(mercado)
            self.assertEqual(health.call_args.args[0], True)

    def test_refresh_loop_schedules_each_provider_independently(self):
        dropi, mercado = gateway.HOSTS[:2]
        calls = []
        def refresh_host(host):
            calls.append(host)
            return 2 if host == dropi else 10
        clock = _Clock(stop_after=6)
        with patch.object(gateway, "time", clock), \
             patch.object(gateway, "refresh_host", side_effect=refresh_host), \
             patch.object(gateway, "publish_health") as publish:
            with self.assertRaises(_StopLoop):
                gateway.refresh()
        self.assertEqual(publish.call_count, 6)
        self.assertEqual(calls.count(dropi), 6)
        self.assertEqual(calls.count(mercado), 2)
        self.assertEqual(clock.sleeps, [2, 2, 2, 2, 2, 2])

    def test_health_aggregates_from_required_provider(self):
        dropi, mercado = gateway.HOSTS[:2]
        future = time.monotonic() + 60
        cases = [
            ({dropi: (("1.1.1.1",), future), mercado: (("8.8.8.8",), future)}, True),
            ({dropi: (("1.1.1.1",), future), mercado: ((), 0.0)}, True),
            ({dropi: (("1.1.1.1",), future), mercado: (("8.8.8.8",), 0.0)}, True),
            ({dropi: ((), 0.0), mercado: (("8.8.8.8",), future)}, False),
            ({dropi: (("1.1.1.1",), 0.0), mercado: (("8.8.8.8",), future)}, False),
            ({dropi: ((), 0.0), mercado: ((), 0.0)}, False),
        ]
        for snapshots, expected in cases:
            with self.subTest(expected=expected), \
                 patch.dict(gateway.SNAPSHOTS, snapshots, clear=True), \
                 patch.object(gateway, "health") as health:
                self.assertEqual(gateway.publish_health(), expected)
                self.assertEqual(health.call_args.args[0], expected)
                if expected:
                    self.assertGreater(health.call_args.args[1], 0)
                providers = health.call_args.kwargs["providers"]
                for host in snapshots:
                    addresses, expiry = snapshots[host]
                    self.assertEqual(providers[gateway.PROVIDERS[host]]["ok"],
                                     bool(addresses) and expiry > time.monotonic())

    def test_publish_health_ttl_follows_required_provider(self):
        dropi, mercado = gateway.HOSTS[:2]
        for dropi_expiry, mercado_expiry, expected_ttl in [
                (110.0, 140.0, 10.0), (140.0, 110.0, 40.0)]:
            with self.subTest(expected_ttl=expected_ttl), \
                 patch.object(gateway.time, "monotonic", return_value=100.0), \
                 patch.dict(gateway.SNAPSHOTS,
                            {dropi: (("1.1.1.1",), dropi_expiry),
                             mercado: (("8.8.8.8",), mercado_expiry)},
                            clear=True), \
                 patch.object(gateway, "health") as health:
                self.assertTrue(gateway.publish_health())
            self.assertEqual(health.call_args.args, (True, expected_ttl))

    def health_cli(self, content):
        with tempfile.TemporaryDirectory() as directory:
            state = Path(directory) / "commerce-health.json"
            if content is not None:
                state.write_text(content)
            with patch.object(gateway, "STATE", state), \
                 patch.object(sys, "argv", ["gateway.py", "--health"]), \
                 patch("faulthandler.register", create=True), \
                 patch.object(gateway.signal, "SIGUSR1", 10, create=True):
                return gateway.main()

    def test_health_cli_fails_closed(self):
        provider = gateway.PROVIDERS[gateway.REQUIRED_PROVIDER]
        future = time.time() + 60
        for content in [
                json.dumps({"ok": True, "until": future}),
                json.dumps({"ok": True, "until": future, "providers": {
                    provider: {"ok": True, "until": future}}})]:
            with self.subTest(content=content):
                self.assertEqual(self.health_cli(content), 0)
        for content in [
                json.dumps({"ok": True, "until": time.time() - 1}),
                json.dumps({"ok": False, "until": future}),
                None, "{not json", "[]",
                json.dumps({"ok": True, "until": future, "providers": {
                    provider: {"ok": False, "until": future}}}),
                json.dumps({"ok": True, "until": future, "providers": {
                    provider: {"ok": True, "until": time.time() - 1}}}),
                json.dumps({"ok": True, "until": future, "providers": {
                    "mercadopago": {"ok": True, "until": future}}})]:
            with self.subTest(content=content):
                self.assertEqual(self.health_cli(content), 1)

    def test_media_host_has_its_own_expiring_set(self):
        text = gateway.guard_script(1000, 1001, 1002)
        self.assertIn("set whatsapp_media { type ipv4_addr; flags timeout; }", text)
        self.assertIn("meta skuid 1000 ip daddr @whatsapp_media tcp dport 443 accept", text)
        self.assertEqual(gateway.PROVIDERS["graph.facebook.com."], "whatsapp")
        self.assertEqual(gateway.REQUIRED_PROVIDER, "api.dropi.co.")

    def test_only_exact_provider_authority(self):
        text = (SERVICE / "squid.conf").read_text()
        self.assertIn("acl exact_providers dstdomain api.dropi.co api.mercadopago.com graph.facebook.com lookaside.fbsbx.com\n", text)
        self.assertIn("acl secure_port port 443\n", text)
        self.assertIn("acl connect_only method CONNECT\n", text)
        self.assertIn("http_access allow wordpress_identity connect_only secure_port exact_providers", text)
        self.assertIn("http_access deny all", text)
        self.assertNotIn("ssl_bump", text)
        self.assertIn("access_log none", text)
        self.assertIn("cache deny all", text)
        self.assertIn("dns_nameservers 127.0.0.1\n", text)
        self.assertEqual(text.count("https_port "), 1)
        self.assertIn(
            "https_port 172.30.246.2:8443 "
            "tls-cert=/run/commerce-secrets/proxy.pem "
            "tls-key=/run/commerce-secrets/proxy.key\n", text)
        self.assertNotIn("sslproxy_cert_error", text)
        self.assertNotIn("tls_outgoing_options", text)
        self.assertNotIn("http_port", text)
        self.assertNotIn("0.0.0.0", text)

    def test_unbound_loopback_and_exact_upstreams(self):
        lines = [line.strip() for line in
                 (SERVICE / "unbound.conf").read_text().splitlines()]
        for expected in ["interface: 127.0.0.1", "port: 5353", "do-ip6: no",
                         "serve-expired: no", "access-control: 127.0.0.0/8 allow",
                         'name: "."']:
            self.assertIn(expected, lines)
        self.assertEqual(
            [line.split(": ", 1)[1] for line in lines
             if line.startswith("forward-addr:")], ["1.1.1.1", "1.0.0.1"])
        self.assertEqual(
            [line for line in lines if line.startswith("access-control:")],
            ["access-control: 127.0.0.0/8 allow"])
        self.assertEqual(sum(line.startswith("forward-zone:")
                             for line in lines), 1)
        for zone in ["local-zone:", "stub-zone:", "auth-zone:", "view:"]:
            self.assertNotIn(zone, "\n".join(lines))

    def test_kernel_guard_separates_sets_and_denies_bypass(self):
        squid_uid, dns_uid = 1000, 1001
        text = gateway.guard_script(squid_uid, dns_uid, 1002)
        for name in gateway.PROVIDERS.values():
            self.assertIn(f"set {name} {{ type ipv4_addr; flags timeout; }}", text)
            self.assertIn(
                f"meta skuid {squid_uid} ip daddr @{name} tcp dport 443 accept", text)
        self.assertEqual(text.count("policy drop"), 3)
        self.assertNotIn("tcp dport 80", text)
        self.assertIn(
            f"meta skuid {dns_uid} ip daddr {{ 1.1.1.1, 1.0.0.1 }} udp dport 53 accept", text)
        self.assertNotIn(f"meta skuid {dns_uid} ip daddr @", text)
        for line in text.splitlines():
            if f"skuid {squid_uid}" in line and line.endswith("accept"):
                self.assertRegex(
                    line, r"ip daddr @(dropi|mercadopago|whatsapp|whatsapp_media) tcp dport 443 accept$")

    def test_no_docker_restart_bypass_or_published_ports(self):
        text = (SERVICE / "compose.yaml").read_text()
        self.assertIn('restart: "no"', text)
        self.assertNotIn("ports:", text)
        self.assertNotIn("privileged:", text)
        self.assertNotIn("docker.sock", text)
        self.assertIn("internal: true", text)


if __name__ == "__main__":
    unittest.main()
