void ref() {
  gErrorIgnoreLevel = kError;
  TH1F h("h_name", "h_title", 4, 0, 4);
  double c[6] = {0, 1, 2, 3, 4, 0};
  h.SetContent(c); h.SetEntries(10); h.SetStats(0);
  std::ofstream("th1.json") << TBufferJSON::ConvertToJSON(&h).Data();
  h.SetLineColor(kGreen); h.GetXaxis()->SetTitle("x title"); h.GetXaxis()->SetLimits(10, 18); h.GetXaxis()->SetRange(2, 3);
  h.SetFillStyle(3001); h.SetFillColorAlpha(2, 0.3); h.SetLineWidth(2);
  std::ofstream("th1b.json") << TBufferJSON::ConvertToJSON(&h).Data();
  double e[4] = {1, 10, 100, 1000};
  TH1F v("v", "var", 3, e); double cv[5] = {0, 5, 6, 7, 0}; v.SetContent(cv); v.SetEntries(18); v.SetStats(0);
  std::ofstream("th1v.json") << TBufferJSON::ConvertToJSON(&v).Data();
  TH2F m("m", "m", 2, 0, 20, 3, 0, 1); double cm[20]; for (int i = 0; i < 20; i++) cm[i] = 0;
  cm[1*4+1] = 1; cm[1*4+2] = 2; cm[2*4+1] = 3; cm[3*4+2] = 4; m.SetContent(cm); m.SetEntries(10); m.SetStats(0);
  std::ofstream("th2.json") << TBufferJSON::ConvertToJSON(&m).Data();
  TH1F r("r", "r", 10, 0, 10); for (int i = 1; i <= 10; i++) r.SetBinContent(i, i); r.SetEntries(55);
  r.Rebin(3);
  std::ofstream("rebin.json") << TBufferJSON::ConvertToJSON(&r).Data();
  printf("FindBin(-1)=%d FindBin(0)=%d FindBin(3.999)=%d FindBin(4)=%d Integral(2,3)=%g kGreen=%d kRed=%d\n", TH1F("q","q",4,0,4).FindBin(-1), TH1F("q2","q",4,0,4).FindBin(0), TH1F("q3","q",4,0,4).FindBin(3.999), TH1F("q4","q",4,0,4).FindBin(4), h.Integral(2,3), (int)kGreen, (int)kRed);
  TH2F m2("m2", "m2", 4, 0, 40, 2, 0, 1); for (int ix = 1; ix <= 4; ix++) for (int iy = 1; iy <= 2; iy++) m2.SetBinContent(ix, iy, ix * 10 + iy); m2.SetEntries(8);
  TH2* rb = m2.RebinX(2);
  std::ofstream("th2rebin.json") << TBufferJSON::ConvertToJSON(&m2).Data();
}
