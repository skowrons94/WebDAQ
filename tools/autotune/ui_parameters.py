"""Physical-unit descriptions shared by the tuner dashboard and the CLI."""
PARAMETERS = [
 dict(id='reg_115C',name='Rise time',group='Energy filter',unit='ns',factor=10,limits=[1,1023],description='Trapezoid rise duration. Longer shaping may reduce fluctuations but increases filter duration.',effect='Noise, ballistic deficit and pulse overlap.'),
 dict(id='reg_1160',name='Flat top',group='Energy filter',unit='ns',factor=10,limits=[1,1023],description='Flat-top duration. Must contain the full height-averaging window.',effect='Readout stability and pile-up window.'),
 dict(id='reg_1168',name='Decay time · pole-zero',group='Energy filter',unit='ns',factor=10,limits=[1,65535],description='Digital decay compensation constant. Corrects tilt and baseline recovery without changing the analog signal.',effect='Flat-top slope, overshoot, undershoot and residual tail.'),
 dict(id='reg_1164',name='Peaking time',group='Readout and baseline',unit='ns',factor=10,limits=[1,2047],description='Nominal readout position relative to the start of the flat top. Keep the averaging window clear of edge transients.',effect='Measured pulse-height bias and stability.'),
 dict(id='peak_mean',name='Peak averaging',group='Readout and baseline',unit='samples',choices=[1,4,16,64],limits=[0,3],description='Samples averaged for trapezoid height measurement. The window must lie within the flat top.',effect='Readout fluctuations and sensitivity to distorted flat tops.'),
 dict(id='baseline_mean',name='Baseline averaging',group='Readout and baseline',unit='samples',choices=[0,16,64,256,1024,4096,16384],limits=[0,6],description='Internal FPGA baseline averaging window, independent of the pretrigger samples visible in the record.',effect='Reference stability and recovery time.'),
 dict(id='reg_116C',name='Trigger threshold',group='Trigger',unit='filter codes',factor=1,limits=[1,16383],description='Discriminator threshold on the RC-CR2 timing filter, not directly on the ADC waveform.',effect='Low-energy efficiency and trigger rate. Continuum is not automatically classified as noise.'),
 dict(id='smoothing_exp',name='Smoothing RC-CR²',group='Trigger',unit='samples',choices=[2,4,8,16,32,64],limits=[0,5],description='Trigger-filter smoothing samples for the x724 profile.',effect='Trigger fluctuations and latency.'),
 dict(id='reg_1174',name='Trigger hold-off',group='Trigger',unit='ns',factor=80,limits=[1,63],description='Post-trigger inhibition interval. Register scaling follows the selected x724 profile.',effect='Retriggering, dead time and efficiency for closely spaced events.'),
 dict(id='reg_1158',name='Input rise time',group='Trigger',unit='ns',factor=10,limits=[1,255],description='Sets the timing-filter scale relative to the pulse leading edge.',effect='Leading-edge discrimination and trigger delay.'),
]

def display(parameter,value):
 return parameter['choices'][int(value)] if 'choices' in parameter else value*parameter['factor']

def raw(parameter,value):
 if isinstance(value,bool) or not isinstance(value,(int,float)):raise ValueError('Numeric value required')
 if 'choices'in parameter:
  if value not in parameter['choices']:raise ValueError('Select a valid discrete value')
  return parameter['choices'].index(value)
 n=value/parameter['factor']
 if not float(n).is_integer():raise ValueError(f"{parameter['name']}: use multiples of {parameter['factor']} {parameter['unit']}")
 return int(n)
