import pandas as pd
from ai_trader.research.fx_month_end import normalize_fx
from ai_trader.backtesting.strategies.portfolio.month_end_fx import direction_for
def test_dst_conversion():
    d=normalize_fx(pd.DataFrame({'timestamp_utc':['2022-01-31T15:00Z','2022-07-29T14:00Z'],'open':[1,1],'high':[1.1,1.1],'low':[.9,.9],'close':[1,1]}))
    assert str(d.timestamp_london.iloc[0].tz) == 'Europe/London'; assert d.timestamp_london.iloc[0].hour==15; assert d.timestamp_london.iloc[1].hour==15
def test_directions_and_no_trade():
    assert direction_for('EURUSD',2)==-1; assert direction_for('EURUSD',-2)==1; assert direction_for('USDJPY',2)==1; assert direction_for('AUDUSD',-2)==1; assert direction_for('GBPUSD',0.5)==0
def test_malformed_rejected():
    try: normalize_fx(pd.DataFrame({'timestamp_utc':['2022-01-01T00:00Z']*2,'open':[1,1],'high':[1,1],'low':[1,1],'close':[1,1]}))
    except ValueError as e: assert 'duplicate' in str(e)
    else: raise AssertionError('duplicate timestamps accepted')
