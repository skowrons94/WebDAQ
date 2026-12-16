"""Target-aware REST client. Algorithms keep one canonical register vocabulary."""
import re
from measure import Client
from target_schema import canonical_registers, physical_key, validate_target


class TargetClient(Client):
    def __init__(self, board='0', channel=1):
        self.board, self.channel = validate_target(board, channel)
        super().__init__()
        boards = super().get('/digitizer/boards')
        board_info = next((b for b in boards if str(b['id']) == self.board), None)
        if not board_info or '724' not in board_info.get('name', '') or board_info.get('dpp') != 'DPP-PHA':
            raise ValueError('Target requires a configured x724 DPP-PHA board')
        if self.channel >= int(board_info.get('chan', 0)):
            raise ValueError('Channel is not present on the selected board')
        state = super().get('/digitizer/connectivity').get(self.board, {})
        if not state.get('connected') or state.get('failed'):
            raise RuntimeError(f'Board {self.board} disconnected or failed')
        registers = super().get(f'/digitizer/{self.board}/registers')
        control=registers.get(physical_key('reg_1180',self.channel),{}).get('value_dec',0)
        if (int(control)>>8)&3:raise ValueError('Decimation is not supported by the current x724 tuning profile')
        mask = registers.get('reg_8120', {}).get('value_dec')
        if mask is not None and not (int(mask) & (1 << self.channel)):
            raise RuntimeError(f'Board {self.board}, channel {self.channel}: channel disabled')

    def get(self, path, data=None):
        logical = path
        if path.startswith('/digitizer/0/'):
            path = path.replace('/digitizer/0/', f'/digitizer/{self.board}/', 1)
            path = re.sub(r'reg_[0-9A-Fa-f]{4}', lambda m: physical_key(m[0], self.channel), path)
        path = re.sub(r'^/histograms/0/1(?=/|\?|$)', f'/histograms/{self.board}/{self.channel}', path)
        path = re.sub(r'^/waveforms/([^/]+)/0/1(?=/|\?|$)', lambda m: f'/waveforms/{m[1]}/{self.board}/{self.channel}', path)
        result = super().get(path, data)
        if logical == '/digitizer/0/registers':
            return canonical_registers(result, self.channel)
        if logical == '/experiment/stats':
            selected = next((b for b in result if str(b['webdaq_id']) == self.board), None)
            if selected is None: raise RuntimeError('Selected board statistics are unavailable')
            row = dict(selected, webdaq_id='0')
            row['channels'] = [dict(c, channel=1) for c in selected.get('channels', []) if int(c['channel']) == self.channel]
            return [row]
        return result
