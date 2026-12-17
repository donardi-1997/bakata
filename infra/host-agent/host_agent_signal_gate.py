"""The fixed-slot gate: one classifier, with in-process read and terminal proofs."""
from dataclasses import dataclass
from weakref import WeakKeyDictionary

import host_agent_envelope as envelope
import host_agent_slot as slot


@dataclass(frozen=True)
class SignalIdentity:
    host_id: str
    host_epoch: int
    sequence: int
    operation_id: str
    version_id: str
    etag: str
    sha256: str

    def __post_init__(self):
        for name, rule in (("host_id", envelope.HOST_ID), ("operation_id", envelope.HEX64),
                           ("etag", slot.ETAG), ("sha256", envelope.HEX64)):
            value = getattr(self, name)
            if type(value) is not str or not rule.fullmatch(value):
                raise envelope.Invalid("invalid-signal-identity")
        if type(self.version_id) is not str:
            raise envelope.Invalid("invalid-signal-identity")
        envelope.opaque_version(self.version_id)
        envelope.positive(self.host_epoch, "host-epoch")
        envelope.positive(self.sequence, "sequence")

    @classmethod
    def from_row(cls, row):
        return cls(**{name: row[name] for name in cls.__dataclass_fields__})

    @classmethod
    def from_delivery(cls, delivery):
        operation = delivery.operation
        return cls(operation["host_id"], operation["host_epoch"], operation["sequence"],
                   operation["operation_id"], delivery.version_id, delivery.etag, delivery.sha256)


@dataclass(frozen=True)
class Decision:
    kind: str
    read: slot.CompleteRead | None


def classify(signal, outcome):
    """Classify the effective read, regardless of which phase performed it."""
    read = slot.accredited_read(outcome)
    if read is None:
        return Decision("pending", None)
    if read.version_id != signal.version_id:
        return Decision("replacement", read)
    if read.sha256 != signal.sha256 or read.etag != signal.etag:
        return Decision("pending", read)
    if read.state == "invalid":
        return Decision("invalid", read)
    if read.state == "ready" and SignalIdentity.from_delivery(outcome["delivery"]) == signal:
        return Decision("ready", read)
    return Decision("pending", read)


class _TerminalSeal:
    pass


class _TerminalOutcome(dict):
    pass


_TERMINALS = WeakKeyDictionary()


def terminal(row, signal):
    """Called by the runtime after a replacement, bound receipt or slot quarantine."""
    result = _TerminalOutcome(row)
    result.seal = _TerminalSeal()
    _TERMINALS[result.seal] = signal, envelope.canonical(row)
    return result


def consumes(result, signal):
    try:
        return (type(result) is _TerminalOutcome and type(result.seal) is _TerminalSeal
                and _TERMINALS.get(result.seal)
                == (SignalIdentity.from_row(signal), envelope.canonical(result)))
    except (AttributeError, TypeError, KeyError, ValueError):
        return False
