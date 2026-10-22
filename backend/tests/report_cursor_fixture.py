"""Scoped in-memory native-cursor protocol adapter, never a Mongo substitute proof."""
import copy

def install(monkeypatch, cls):
    def sort(self, field, direction=1):
        pairs=field if isinstance(field,list) else [(field,direction)]
        for key,order in reversed(pairs):self.rows.sort(key=lambda row: str(row.get(key) or ''),reverse=order<0)
        return self
    def chain(self,*args):return self
    def iterate(self):self._report_position=0;return self
    async def next_row(self):
        index=self._report_position
        if index>=len(self.rows):raise StopAsyncIteration
        self._report_position+=1;return copy.deepcopy(self.rows[index])
    async def close(self):self._report_closed=True
    async def to_list(self,length=None):return copy.deepcopy(self.rows if length is None else self.rows[:length])
    for key,value in [('sort',sort),('batch_size',chain),('max_time_ms',chain),('__aiter__',iterate),('__anext__',next_row),('close',close),('to_list',to_list)]:monkeypatch.setattr(cls,key,value,raising=False)
