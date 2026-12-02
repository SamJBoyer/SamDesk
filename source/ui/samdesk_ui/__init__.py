"""SamDesk UI kit: the Dear PyGui pieces node front-ends and panels share.

``layout`` (tokens and builders), ``cables`` (typed pins and graph reads),
``hosted_model`` (a node's model hosted in the canvas, and the ``ModelView``
base its view builds on, until the canvas is a runner viewer),
``frame_pump``, ``zoom``, ``hit_test``, ``scroll_box``, and the ``panel``
protocol. Anything that must run without a display belongs in
``samdesk_contracts`` instead; this package may import contracts, never the
reverse.
"""
