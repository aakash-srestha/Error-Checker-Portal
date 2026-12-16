"""
collector package
=================

Everything needed to pull interface data off a Juniper device:

* jumphost_provider.py  - abstract interface (the ONLY thing other code imports)
* providers/            - concrete jumphost implementations (SSH today, OAuth later)
* juniper_client.py     - runs Junos CLI commands over a DeviceSession
* parser.py / normalizer.py - turn Junos JSON into flat, typed records
* service.py            - orchestrates connect -> collect -> store -> publish
"""
