// One test subscriber. The key and OPc are UERANSIM's published sample values, not secrets.
// Safe to run again: an existing subscriber keeps its sequence number, which the network counts up.
db.subscribers.updateOne({ imsi: "999700000000001" }, { $setOnInsert: {
  schema_version: NumberInt(1),
  msisdn: [], imeisv: [], mme_host: [], mme_realm: [], purge_flag: [],
  security: {
    k: "465B5CE8B199B49FAA5F0A2EE238A6BC", op: null, opc: "E8ED289DEBA952E4283B54E88E6183CA",
    amf: "8000", sqn: NumberLong(0),
  },
  ambr: { downlink: { value: NumberInt(1), unit: NumberInt(3) }, uplink: { value: NumberInt(1), unit: NumberInt(3) } },
  slice: [{
    sst: NumberInt(1), default_indicator: true,
    session: [{
      name: "internet", type: NumberInt(1),
      qos: { index: NumberInt(9), arp: { priority_level: NumberInt(8), pre_emption_capability: NumberInt(1), pre_emption_vulnerability: NumberInt(1) } },
      ambr: { downlink: { value: NumberInt(1), unit: NumberInt(3) }, uplink: { value: NumberInt(1), unit: NumberInt(3) } },
      pcc_rule: [],
    }],
  }],
  access_restriction_data: NumberInt(32), subscriber_status: NumberInt(0),
  network_access_mode: NumberInt(0), subscribed_rau_tau_timer: NumberInt(12), __v: NumberInt(0),
} }, { upsert: true });
