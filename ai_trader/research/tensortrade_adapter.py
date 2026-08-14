"""Small constrained event environment; uses TensorTrade interfaces when installed."""
import numpy as np

class ConstrainedFXEventEnv:
    ACTIONS = {0:0.0, 1:0.25, 2:0.50, 3:1.0}
    def __init__(self, events, costs_bps=2.0): self.events=events.reset_index(drop=True); self.costs_bps=costs_bps; self.i=0
    def reset(self, *, seed=None, options=None):
        if seed is not None: np.random.seed(seed)
        self.i=0; return self._obs(), {}
    def _obs(self):
        if self.i>=len(self.events): return np.zeros(1,dtype=np.float32)
        r=self.events.iloc[self.i]; return np.asarray([r.get(c,0.0) for c in ["z_score","relative_return","local_return","benchmark_return"]],dtype=np.float32)
    def step(self, action):
        if int(action) not in self.ACTIONS: raise ValueError("action must be 0..3")
        r=self.events.iloc[self.i]; direction=int(r.get("direction",0)); size=self.ACTIONS[int(action)] if direction else 0.0
        reward=float(r.get("gross_return",0.0))*size-float(self.costs_bps)/10000*size if direction else 0.0
        self.i+=1; done=self.i>=len(self.events); return self._obs(), reward, done, False, {"size":size,"direction":direction}
