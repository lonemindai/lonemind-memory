from harness import Env
import lmnetd

env = Env(peers={"blue": "remote", "gold": "partner"})
try:
    service = lmnetd.Service(env.cfg)
    service.start()
    for peer, seat in (("blue", "remote"), ("gold", "partner")):
        for who in ("remote", "partner", "amber"):
            reply = service.serve_peer(dict(call="list", seat=who), peer=peer)
            assert reply["ok"] == (who == seat), reply
        assert not service.serve_peer(dict(call="erase", seat=seat), peer=peer)["ok"]
    assert not service.serve_peer(dict(call="list", seat="remote"), peer="other")["ok"]
    print("peer policy OK")
finally:
    env.close()
