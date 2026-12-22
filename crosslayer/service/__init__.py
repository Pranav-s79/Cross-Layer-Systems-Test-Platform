"""The platform service: one CrossLayer shared by several teams, over HTTP.

A thin layer over what the core already does: bundles are checked by
``verify_bundle``, listed from ``RunIndex``, compared by ``compare_bundles``, and
contracts are diffed by ``diff_contracts``. What this package adds is who may do
what (``auth``), a record of it (``audit``), approval of contract changes
(``registry``), and telling the owner once when a contract starts failing
(``notify``).

Every module that defines a tuple named ``ROUTES`` is served; see
:func:`crosslayer.service.server.collect_routes`. Standard library only.
"""
