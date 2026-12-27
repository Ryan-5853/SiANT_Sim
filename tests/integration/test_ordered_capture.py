"""Small hooks checks for failed setup and wrong position staging."""
from pathlib import Path
from tempfile import TemporaryDirectory
import sys
import unittest

sys.path.insert(0,str(Path(__file__).resolve().parent))
import ordered_capture as op

torch = op.torch


class TestHooks(unittest.TestCase):
    def test_bad_rotary(self):
        h = op.Hooks(None)
        out = [torch.empty((1,2,64)) for _ in range(2)]
        with self.assertRaisesRegex(ValueError,"rotary indices"):
            h.table(None,[None, torch.tensor([[0,2]])],out)
        with self.assertRaisesRegex(ValueError,"rotary indices"):
            h.table(None,[None, torch.tensor([[1,2]])],out)
        x,y = h.table(None,[None,torch.tensor([[0,1]])],out)
        self.assertTrue(torch.all(x[0,0]==1) and torch.all(y[0,0]==0))
        self.assertTrue(torch.equal(x[:,:,:32],x[:,:,32:]))
        h.table(None,[None,torch.tensor([[2,3]])],out)
        with self.assertRaisesRegex(ValueError,"rotary indices"):
            h.table(None,[None,torch.tensor([[2,3]])],out)
        with self.assertRaisesRegex(ValueError,"layer history"):
            h.heads(None,[torch.empty(1,2,576)],0)

    def test_unwind(self):
        h = op.Hooks(None)
        restore = op.llama.apply_rotary_pos_emb
        class Dummy:
            class model:
                rotary_emb = norm = torch.nn.Identity()
                layers = []
            lm_head = torch.nn.Identity()
        with self.assertRaises(AttributeError):
            h.run(Dummy(),op.ARITH,False,[])
        self.assertIs(restore,op.llama.apply_rotary_pos_emb)
        dummy = torch.tensor([1.0])
        self.assertIs(Dummy.model.rotary_emb(dummy),dummy)
        self.assertIs(Dummy.lm_head(dummy),dummy)
        with self.assertRaisesRegex(ValueError,"one session"):
            h.run(Dummy(),op.ARITH,False,[])
        with self.assertRaisesRegex(ValueError,"unknown operator"):
            op.Hooks(None).run(Dummy(),("extra",),False,[])

    def test_numeric(self):
        with TemporaryDirectory() as d:
            lib = op.compile_ops(Path(d))
            h = op.Hooks(lib)
            x = torch.ones((1,1,576))
            class Norm:
                variance_epsilon = 1e-5
                weight = torch.ones(576)
            with self.assertRaisesRegex(ValueError,"arithmetic"):
                h.rms(Norm(),[x*torch.finfo(x.dtype).max],x)
            with self.assertRaisesRegex(ValueError,"float inputs"):
                h.silu(None,[x.double()],x)
            with self.assertRaisesRegex(ValueError,"dense layout"):
                h.linear(torch.nn.Linear(576,1,bias=True),[x],torch.empty(1,1,1))


if __name__=="__main__":
    unittest.main()
