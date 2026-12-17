
        const esc = value => String(value ?? '').replace(/[&<>'"]/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;',"'":'&#39;','"':'&quot;'}[c]));
        const num = value => Number(value || 0);
        const fmt = (value, digits=2) => num(value).toLocaleString(undefined,{minimumFractionDigits:digits,maximumFractionDigits:digits});
        async function loadDashboard(){
            try {
                const res=await fetch('/api/dashboard',{cache:'no-store'}); if(!res.ok) throw new Error('Dashboard API unavailable');
                const data=await res.json(); render(data);
            } catch(error) { document.getElementById('updated').textContent='Dashboard unavailable'; console.error(error); }
        }
        function render(data){
            const s=data.summary||{}, all=s.all||{}, trades=data.trades||[], history=data.trade_history||{}, signals=data.signals||[], events=data.events||[];
            const open=trades.filter(t=>String(t.status).toUpper()==='OPEN'); const pnl=trades.reduce((sum,t)=>sum+num(t.realized_profit||t.current_profit||0),0);
            const kpis=[['MONITOR EVENTS',all.total||0,'last 200'],['SIGNALS DETECTED',all.signal_detected||0,'from live feeds'],['ORDERS PLACED',all.order_placed||0,'executions'],['OPEN POSITIONS',open.length,'currently active'],['FAILED ORDERS',all.order_failed||0,'needs review'],['ACCOUNT P/L',fmt(pnl),'realized + floating']];
            document.getElementById('kpis').innerHTML=kpis.map((k,i)=>{const cardClass=i===3?'accent':(i===5?(pnl>=0?'win':'loss'):'');const valueClass=i===5?(pnl>=0?'profit':'loss'):'';return `<div class="card ${cardClass}"><div class="label">${esc(k[0])}</div><div class="value ${valueClass}">${esc(k[1])}</div><div class="subvalue">${esc(k[2])}</div></div>`}).join('');
            document.getElementById('updated').textContent='Updated '+(data.generated_at||'just now');
            document.getElementById('positionCount').textContent=`${open.length} open`;
            document.getElementById('positions').innerHTML=open.length?open.map(t=>{const side=String(t.side).toUpperCase(), cls=side==='SELL'?'sidesell':'sidebuy', profit=num(t.current_profit||t.realized_profit||0); return `<div class="position"><div><div class="ticket">${esc(t.ticket)}</div><div class="positionname ${cls}">${esc(side)} ${esc(t.symbol||'XAUUSD')}</div><div class="muted small">${fmt(t.open_price,3)} → ${fmt(t.current_price,3)}</div></div><div class="positionright"><div class="${profit>=0?'profit':'loss'}" style="font-weight:760">${profit>=0?'+':''}${fmt(profit)}</div><div class="muted small">SL ${fmt(t.sl,2)} · TP ${fmt(t.tp,2)}</div></div></div>`}).join(''):'<div class="empty">No open positions</div>';
            renderPnl(trades,history);
            document.getElementById('signalsBody').innerHTML=signals.slice().reverse().slice(0,25).map(s=>{const z=s.entry_zone||{};const range=(num(z.minimum)||num(z.maximum))?`${fmt(z.minimum)} – ${fmt(z.maximum)}`:'Not specified';const code=String(s.status_code||'').toLowerCase();return `<tr><td class="mono">${esc(s.signal_id||'-')}</td><td>${esc(s.symbol||'-')}</td><td class="${String(s.side).toUpperCase()==='SELL'?'sidesell':'sidebuy'}">${esc(s.side||'-')}</td><td class="mono">${esc(range)}</td><td><span class="badge ${esc(code)}">${esc(s.status||'-')}</span></td><td class="mono">${esc(s.mt5_ticket||'-')}</td><td class="muted">${esc(String(s.updated_at||'-').replace(/:\d{2}$/,''))}</td></tr>`}).join('')||'<tr><td colspan="7" class="empty">No signals in the database yet</td></tr>';
            document.getElementById('eventsBody').innerHTML=events.slice().reverse().slice(0,18).map(e=>{const ts=String(e.timestamp||'').split(' ')[1]||String(e.timestamp||'—').slice(0,16);return `<div class="event"><span class="eventtime">${esc(ts)}</span><span class="eventsource">${esc(e.source||'-')}</span><span class="eventmsg" title="${esc(e.message||'')}">${esc(e.message||'-')}</span></div>`}).join('')||'<div class="empty">No recent activity</div>';
        }
        function renderPnl(trades,history){
            const target=document.getElementById('pnlChart'); if(!trades.length){target.innerHTML='<div class="empty">Waiting for trade data</div>';return;}
            const series=[]; trades.forEach(t=>{const pts=history[String(t.ticket)]||[];pts.forEach(p=>series.push({x:String(p.timestamp||''),y:num(p.profit||0)}));});
            if(!series.length){const latest=trades.map(t=>num(t.realized_profit||t.current_profit||0));target.innerHTML=svgLine(latest);return;} target.innerHTML=svgLine(series.map(p=>p.y));
        }
        function svgLine(values){if(!values.length)return'<div class="empty">Waiting for trade data</div>';const w=520,h=230,pad=20,lo=Math.min(0,...values),hi=Math.max(0,...values),range=hi-lo||1;const x=i=>pad+i*(w-pad*2)/Math.max(1,values.length-1), y=v=>h-pad-(v-lo)/range*(h-pad*2);const pts=values.map((v,i)=>`${x(i)},${y(v)}`).join(' ');const zero=y(0);return `<svg viewBox="0 0 ${w} ${h}" preserveAspectRatio="none"><defs><linearGradient id="fill" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stop-color="#42d392" stop-opacity=".28"/><stop offset="1" stop-color="#42d392" stop-opacity="0"/></linearGradient></defs><line x1="${pad}" y1="${zero}" x2="${w-pad}" y2="${zero}" stroke="#42506a" stroke-dasharray="4 5"/><polygon points="${pad},${h-pad} ${pts} ${w-pad},${h-pad}" fill="url(#fill)"/><polyline points="${pts}" fill="none" stroke="#42d392" stroke-width="2.5" vector-effect="non-scaling-stroke"/></svg>`}
        loadDashboard(); setInterval(loadDashboard,10000);
    