"""Z89: connections to carriers behind one interface (stowmesh/carriers.py calls them after the commit, never inside a
transaction). An adapter gets the carrier's config (JSON without secrets — a secret is read from the environment
variable named in a key ending with _env) and answers:

  create(shipment)  -> [{"parcel_id", "tracking_no", "zpl"}]   one shipment of the parcels of an order
  cancel(parcels)   -> None                                  parcels = [{"parcel_id", "tracking_no"}]
  close_day(parcels) -> {"doc_no": …}                         handover list of the shipped parcels

shipment = {"reference", "order": {…}, "ship_to": {…}, "sender": {…}, "service", "cod", "parcels": [{"parcel_id",
"sscc", "weight_kg", "no", "count"}]}. An error of the carrier is CarrierError (the request stays failed with the
text, the scheduler tries again). A new carrier = a new class in ADAPTERS; nothing else changes.
"""
import os
import re

from .label_zpl import _esc


class CarrierError(Exception):
    """The carrier refused or did not answer — the text goes to carrier_request.error."""


class Adapter:
    labels = True                    # the carrier gives tracking numbers and labels (False = they come from elsewhere)
    keys = {}                        # allowed config keys: name -> type

    def __init__(self, config):
        self.config = config

    @classmethod
    def check(cls, config):
        """Errors of the config (a list of texts); a secret must not be in it, only the name of its variable."""
        errs = []
        for k, v in config.items():
            if re.search(r"(pass|secret|token|key)", k, re.I) and not k.endswith("_env"):
                errs.append(f"{k}: a secret does not belong to the config — give the environment variable in {k}_env")
            elif k not in cls.keys and not k.endswith("_env"):
                errs.append(f"{k}: unknown key (known: {', '.join(sorted(cls.keys)) or 'none'})")
            elif k in cls.keys and not isinstance(v, cls.keys[k]):
                errs.append(f"{k}: wrong type")
        return errs

    def secret(self, name):
        var = self.config.get(f"{name}_env")
        value = os.environ.get(var) if var else None
        if not value:
            raise CarrierError(f"the secret {name} is missing (environment variable {var or name + '_env'})")
        return value

    def create(self, shipment):
        raise CarrierError("this carrier does not create shipments — the tracking number is scanned")

    def cancel(self, parcels):
        raise CarrierError("this carrier does not cancel shipments")

    def close_day(self, parcels):
        raise CarrierError("this carrier has no handover list")


class Manual(Adapter):
    """No connection: the label is printed elsewhere (the carrier's web, a marketplace) and its number is scanned at
    the packing table (set_parcel_tracking). tracking_pattern = regular expression the number must match."""
    labels = False
    keys = {"tracking_pattern": str, "tracking_url": str}

    @classmethod
    def check(cls, config):
        errs = super().check(config)
        if "tracking_pattern" in config:
            try:
                re.compile(config["tracking_pattern"])
            except re.error as e:
                errs.append(f"tracking_pattern: {e}")
        return errs

    def cancel(self, parcels):
        return None                  # nothing was ordered at the carrier

    def close_day(self, parcels):
        return {"doc_no": None, "parcels": len(parcels)}


class Trial(Adapter):
    """A carrier for trials and tests: tracking number TST + the last 10 digits of the SSCC, a simple ZPL label.
    fail = text -> every call fails with it (a carrier that is down)."""
    keys = {"fail": str, "tracking_pattern": str, "tracking_url": str}

    def _fail(self):
        if self.config.get("fail"):
            raise CarrierError(self.config["fail"])

    def create(self, shipment):
        self._fail()
        out = []
        to = shipment["ship_to"]
        for p in shipment["parcels"]:
            no = "TST" + p["sscc"][-10:]
            fd = "^FH\\^FD"
            zpl = ("^XA^CI28^PW812^LL1218"
                   "^FO40,40^A0N,60,60^FDTEST CARRIER^FS"
                   f"^FO40,130^A0N,40,40{fd}{_esc(to.get('name') or '')}^FS"
                   f"^FO40,180^A0N,40,40{fd}{_esc(to.get('city') or '')} {_esc(to.get('country') or '')}^FS"
                   f"^FO40,260^A0N,40,40{fd}{p['no']}/{p['count']}  {_esc(shipment['reference'])}^FS"
                   f"^FO40,340^BY3^BCN,200,Y,N,N^FD{no}^FS^XZ")
            out.append({"parcel_id": p["parcel_id"], "tracking_no": no, "zpl": zpl})
        return out

    def cancel(self, parcels):
        self._fail()

    def close_day(self, parcels):
        self._fail()
        return {"doc_no": f"TST-{len(parcels)}", "parcels": len(parcels)}


ADAPTERS = {"manual": Manual, "test": Trial}
