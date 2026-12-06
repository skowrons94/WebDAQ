"""
Histograms for the pages, with or without ROOT.

Every spectrum, waveform and PSD map the pages draw is a ROOT histogram sent
as JSON and drawn by JSROOT in the browser. Building that JSON used to need
PyROOT on the DAQ computer — which pip does not provide, and which is not
available on every system. Without it nothing was drawn at all.

`ROOT` here is PyROOT when it can be imported, and otherwise a small stand-in
with the handful of things the server uses: TH1F, TH2F, their axes, rebinning,
integrals, the drawing attributes, and the conversion to the JSON JSROOT
reads. The stand-in is checked field by field against what ROOT itself writes
(tests/test_hist.py, tests/data/root_reference/).

    from ..utils.hist import ROOT, to_json, USING_ROOT

Use `to_json(histogram)` rather than TBufferJSON directly: it works for both.
"""

import json
import logging
from typing import Optional

import numpy as np

logger = logging.getLogger(__name__)

K_NO_STATS = 1 << 9          # TH1::kNoStats
K_AXIS_RANGE = 1 << 11       # TAxis::kAxisRange


class _Axis:
    def __init__(self, name: str, nbins: int = 1, xmin: float = 0.0, xmax: float = 1.0, edges=None):
        self.name = name
        self.title = ''
        self.nbins = int(nbins)
        self.xmin = float(xmin)
        self.xmax = float(xmax)
        self.edges = None if edges is None else np.asarray(edges, dtype=np.float64)
        if self.edges is not None:
            self.xmin, self.xmax = float(self.edges[0]), float(self.edges[-1])
        self.first = 0
        self.last = 0
        self.bits = 0

    def copy(self) -> '_Axis':
        other = _Axis(self.name, self.nbins, self.xmin, self.xmax,
                      None if self.edges is None else self.edges.copy())
        other.title, other.first, other.last, other.bits = self.title, self.first, self.last, self.bits
        return other

    # ── as ROOT's TAxis ──
    def SetTitle(self, title: str) -> None:
        self.title = str(title)

    def GetTitle(self) -> str:
        return self.title

    def GetNbins(self) -> int:
        return self.nbins

    def GetXmin(self) -> float:
        return self.xmin

    def GetXmax(self) -> float:
        return self.xmax

    def SetLimits(self, xmin: float, xmax: float) -> None:
        """New limits for the same bins (ROOT drops variable edges too)."""
        self.xmin, self.xmax, self.edges = float(xmin), float(xmax), None

    def SetRange(self, first: int = 0, last: int = 0) -> None:
        self.first, self.last = int(first), int(last)
        if first == 0 and last == 0:
            self.bits &= ~K_AXIS_RANGE
        else:
            self.bits |= K_AXIS_RANGE

    def GetBinLowEdge(self, index: int) -> float:
        if self.edges is not None and 1 <= index <= self.nbins + 1:
            return float(self.edges[index - 1])
        return self.xmin + (index - 1) * (self.xmax - self.xmin) / self.nbins

    def GetBinWidth(self, index: int) -> float:
        return self.GetBinLowEdge(index + 1) - self.GetBinLowEdge(index)

    def GetBinCenter(self, index: int) -> float:
        return self.GetBinLowEdge(index) + 0.5 * self.GetBinWidth(index)

    def FindBin(self, x: float) -> int:
        """1..nbins; 0 below the axis, nbins + 1 at or above its end."""
        if x < self.xmin:
            return 0
        if not x < self.xmax:
            return self.nbins + 1
        if self.edges is not None:
            return int(np.searchsorted(self.edges, x, side='right'))
        return 1 + int(self.nbins * (x - self.xmin) / (self.xmax - self.xmin))

    def as_json(self) -> dict:
        return {
            '_typename': 'TAxis', 'fUniqueID': 0, 'fBits': self.bits, 'fName': self.name,
            'fTitle': self.title, 'fNdivisions': 510, 'fAxisColor': 1, 'fLabelColor': 1,
            'fLabelFont': 42, 'fLabelOffset': 0.005, 'fLabelSize': 0.035, 'fTickLength': 0.03,
            'fTitleOffset': 0 if self.name == 'yaxis' else 1, 'fTitleSize': 0.035, 'fTitleColor': 1,
            'fTitleFont': 42, 'fNbins': self.nbins, 'fXmin': _number(self.xmin),
            'fXmax': _number(self.xmax),
            'fXbins': [] if self.edges is None else [_number(e) for e in self.edges],
            'fFirst': self.first, 'fLast': self.last, 'fBits2': 0, 'fTimeDisplay': False,
            'fTimeFormat': '', 'fLabels': None, 'fModLabs': None,
        }


def _number(value):
    """An integer where the value is one: what ROOT writes, and shorter."""
    value = float(value)
    return int(value) if value.is_integer() and abs(value) < 1e15 else value


class _Histogram:
    _typename = ''

    def __init__(self, name: str, title: str):
        self.name, self.title = str(name), str(title)
        self.bits = 8
        self.entries = 0.0
        self.line_color, self.line_width = 602, 1
        self.fill_color, self.fill_style = 0, 1001
        self.xaxis = _Axis('xaxis')
        self.yaxis = _Axis('yaxis')
        self.zaxis = _Axis('zaxis')
        self.content = np.zeros(0, dtype=np.float64)

    def _copy_from(self, other: '_Histogram') -> None:
        self.name, self.title, self.bits, self.entries = other.name, other.title, other.bits, other.entries
        self.line_color, self.line_width = other.line_color, other.line_width
        self.fill_color, self.fill_style = other.fill_color, other.fill_style
        self.xaxis, self.yaxis, self.zaxis = other.xaxis.copy(), other.yaxis.copy(), other.zaxis.copy()
        self.content = other.content.copy()

    # ── as ROOT's TH1 ──
    def GetName(self) -> str:
        return self.name

    def GetTitle(self) -> str:
        return self.title

    def SetTitle(self, title: str) -> None:
        self.title = str(title)

    def GetXaxis(self) -> _Axis:
        return self.xaxis

    def GetYaxis(self) -> _Axis:
        return self.yaxis

    def GetNbinsX(self) -> int:
        return self.xaxis.nbins

    def SetContent(self, content) -> None:
        """Every cell, underflow and overflow included, as ROOT orders them."""
        content = np.asarray(content, dtype=np.float64).ravel()
        if content.size != self.content.size:
            raise ValueError(f'{self.name}: {content.size} values for {self.content.size} cells')
        self.content = content.copy()

    def SetEntries(self, entries: float) -> None:
        self.entries = float(entries)

    def GetEntries(self) -> float:
        return self.entries

    def SetStats(self, stats=True) -> None:
        if stats:
            self.bits &= ~K_NO_STATS
        else:
            self.bits |= K_NO_STATS

    def SetLineColor(self, color: int) -> None:
        self.line_color = int(color)

    def SetLineWidth(self, width: int) -> None:
        self.line_width = int(width)

    def SetFillStyle(self, style: int) -> None:
        self.fill_style = int(style)

    def SetFillColor(self, color: int) -> None:
        self.fill_color = int(color)

    def SetFillColorAlpha(self, color: int, alpha: float) -> None:
        # ROOT allocates a transparent copy of the colour, which does not
        # travel in the JSON either: the colour itself is what arrives.
        self.fill_color = int(color)

    def _extra_json(self) -> dict:
        return {}

    def as_json(self) -> dict:
        body = {
            '_typename': self._typename, 'fUniqueID': 0, 'fBits': self.bits, 'fName': self.name,
            'fTitle': self.title, 'fLineColor': self.line_color, 'fLineStyle': 1,
            'fLineWidth': self.line_width, 'fFillColor': self.fill_color,
            'fFillStyle': self.fill_style, 'fMarkerColor': 1, 'fMarkerStyle': 1, 'fMarkerSize': 1,
            'fNcells': int(self.content.size), 'fXaxis': self.xaxis.as_json(),
            'fYaxis': self.yaxis.as_json(), 'fZaxis': self.zaxis.as_json(), 'fBarOffset': 0,
            'fBarWidth': 1000, 'fEntries': _number(self.entries), 'fTsumw': 0, 'fTsumw2': 0,
            'fTsumwx': 0, 'fTsumwx2': 0, 'fMaximum': -1111, 'fMinimum': -1111, 'fNormFactor': 0,
            'fContour': [], 'fSumw2': [], 'fOption': '',
            'fFunctions': {'_typename': 'TList', 'name': 'TList', 'arr': [], 'opt': []},
            'fBufferSize': 0, 'fBuffer': [], 'fBinStatErrOpt': 0, 'fStatOverflows': 2,
        }
        body.update(self._extra_json())
        # Counts are whole numbers almost always: written as such, a spectrum
        # is a third of the size it is with a ".0" on every bin.
        if np.all(np.mod(self.content, 1) == 0) and np.all(np.abs(self.content) < 2 ** 53):
            body['fArray'] = self.content.astype(np.int64).tolist()
        else:
            body['fArray'] = self.content.tolist()
        return body


class TH1F(_Histogram):
    """TH1F(name, title, nbins, xmin, xmax), TH1F(name, title, nbins, edges), or TH1F(other)."""
    _typename = 'TH1F'

    def __init__(self, name, title=None, nbins=None, xmin=None, xmax=None):
        if isinstance(name, TH1F):
            super().__init__(name.name, name.title)
            self._copy_from(name)
            return
        super().__init__(name, title)
        if xmax is None:
            self.xaxis = _Axis('xaxis', nbins, edges=xmin)
        else:
            self.xaxis = _Axis('xaxis', nbins, xmin, xmax)
        self.content = np.zeros(self.xaxis.nbins + 2, dtype=np.float64)

    def GetDimension(self) -> int:
        return 1

    def FindBin(self, x: float) -> int:
        return self.xaxis.FindBin(x)

    def GetBinContent(self, index: int) -> float:
        return float(self.content[index]) if 0 <= index < self.content.size else 0.0

    def SetBinContent(self, index: int, value: float) -> None:
        if 0 <= index < self.content.size:
            self.content[index] = value

    def Integral(self, first: Optional[int] = None, last: Optional[int] = None) -> float:
        """The sum of bins first..last, both included; all of them by default."""
        n = self.xaxis.nbins
        first = 1 if first is None else max(0, int(first))
        last = n if last is None else min(n + 1, int(last))
        if last < first:
            last = n + 1             # as ROOT does: on to the overflow
        return float(self.content[first:last + 1].sum())

    def Rebin(self, group: int = 2) -> 'TH1F':
        """Merge every `group` bins, in place. Bins left over go to the overflow, as in ROOT."""
        group = int(group)
        n = self.xaxis.nbins
        if group <= 1 or group > n:
            return self
        new_n = n // group
        used = new_n * group
        inner = self.content[1:1 + used].reshape(new_n, group).sum(axis=1)
        overflow = self.content[1 + used:].sum()
        new_max = self.xaxis.GetBinLowEdge(used + 1)
        edges = None if self.xaxis.edges is None else self.xaxis.edges[0:used + 1:group]
        title = self.xaxis.title
        self.xaxis = _Axis('xaxis', new_n, self.xaxis.xmin, new_max, edges)
        self.xaxis.title = title
        self.content = np.concatenate(([self.content[0]], inner, [overflow]))
        return self


class TH2F(_Histogram):
    """TH2F(name, title, nx, xmin, xmax, ny, ymin, ymax). Cells are x-fastest, as in ROOT."""
    _typename = 'TH2F'

    def __init__(self, name, title, nx, xmin, xmax, ny, ymin, ymax):
        super().__init__(name, title)
        self.xaxis = _Axis('xaxis', nx, xmin, xmax)
        self.yaxis = _Axis('yaxis', ny, ymin, ymax)
        self.content = np.zeros((self.xaxis.nbins + 2) * (self.yaxis.nbins + 2), dtype=np.float64)

    def GetDimension(self) -> int:
        return 2

    def RebinX(self, group: int = 2) -> 'TH2F':
        group = int(group)
        nx, ny = self.xaxis.nbins, self.yaxis.nbins
        if group <= 1 or group > nx:
            return self
        new_nx = nx // group
        used = new_nx * group
        grid = self.content.reshape(ny + 2, nx + 2)
        inner = grid[:, 1:1 + used].reshape(ny + 2, new_nx, group).sum(axis=2)
        overflow = grid[:, 1 + used:].sum(axis=1, keepdims=True)
        new_max = self.xaxis.GetBinLowEdge(used + 1)
        title = self.xaxis.title
        self.xaxis = _Axis('xaxis', new_nx, self.xaxis.xmin, new_max)
        self.xaxis.title = title
        self.content = np.hstack((grid[:, :1], inner, overflow)).ravel()
        return self

    def _extra_json(self) -> dict:
        return {'fScalefactor': 1, 'fTsumwy': 0, 'fTsumwy2': 0, 'fTsumwxy': 0}


class _StandIn:
    """What the server uses of the ROOT module, without ROOT."""
    TH1F = TH1F
    TH2F = TH2F
    kGreen = 416
    kRed = 632
    kError = 3000
    gErrorIgnoreLevel = 0


try:
    import ROOT                                          # noqa: F401
    ROOT.gErrorIgnoreLevel = ROOT.kError
    USING_ROOT = True
except Exception as e:                                   # ImportError, or a ROOT that will not load
    ROOT = _StandIn()
    USING_ROOT = False
    logger.info(f'PyROOT is not available ({e}): the plots are built without it')


def to_json(histogram) -> Optional[str]:
    """The JSON JSROOT draws, for a histogram of either kind; None for none."""
    if histogram is None:
        return None
    if isinstance(histogram, _Histogram):
        return json.dumps(histogram.as_json(), separators=(',', ':'))
    from ROOT import TBufferJSON
    return str(TBufferJSON.ConvertToJSON(histogram).Data())


def thin_json(text: Optional[str], width: float, lo: Optional[float] = None,
              hi: Optional[float] = None) -> Optional[str]:
    """
    A 1-D spectrum with no more bins than the plot has pixels in its visible
    range: neighbouring bins are merged by a power of two that divides the bin
    count, keeping the highest of each group. The highest, not the sum: the
    plot looks as the full spectrum does at that width (a pixel shows the top
    of its bins) and the y axis stays counts per channel, whatever the zoom.
    Under- and overflow, the entries and the axis limits are unchanged; the
    bin errors are dropped. Anything else (a TH2, variable bins, a ROOT
    compressed array) comes back as it was.

    width: plot pixels; lo, hi: the visible x range, in axis units.
    """
    if not text or not width or width <= 0:
        return text
    try:
        h = json.loads(text)
        axis = h.get('fXaxis') or {}
        arr = h.get('fArray')
        nb = int(axis.get('fNbins') or 0)
        if (not str(h.get('_typename', '')).startswith('TH1') or not isinstance(arr, list)
                or len(arr) != nb + 2 or (axis.get('fXbins') or [])):
            return text
        xmin, xmax = float(axis['fXmin']), float(axis['fXmax'])
        lo = xmin if lo is None else max(xmin, float(lo))
        hi = xmax if hi is None else min(xmax, float(hi))
        if not hi > lo or not xmax > xmin:
            lo, hi = xmin, xmax
        visible = nb * (hi - lo) / (xmax - xmin)
        k = 1
        while k * 2 <= visible / width and nb % (k * 2) == 0:
            k *= 2
        if k == 1:
            return text
        inner = np.asarray(arr[1:-1], dtype=float).reshape(-1, k).max(axis=1)
        h['fArray'] = [arr[0], *inner.tolist(), arr[-1]]
        h['fNcells'] = nb // k + 2
        axis['fNbins'] = nb // k
        h['fSumw2'] = []
        # How many channels each bin now stands for: sums over bins are not counts.
        h['fThinned'] = k
        return json.dumps(h, separators=(',', ':'))
    except (ValueError, TypeError, KeyError):
        return text
