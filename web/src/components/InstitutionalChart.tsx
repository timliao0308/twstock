import {
  Bar,
  BarChart,
  CartesianGrid,
  Legend,
  ReferenceLine,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from 'recharts'
import { InstitutionalDay } from '../api'

type Props = {
  days: InstitutionalDay[]
}

export default function InstitutionalChart({ days }: Props) {
  const data = days.map((d) => ({
    date: d.date,
    外資: d.foreign,
    投信: d.trust,
    自營: d.dealer,
  }))

  return (
    <div style={{ width: '100%', height: 300 }}>
      <ResponsiveContainer>
        <BarChart data={data} margin={{ top: 10, right: 20, bottom: 10, left: 10 }} stackOffset="sign">
          <CartesianGrid stroke="#2a2f3a" strokeDasharray="3 3" />
          <XAxis dataKey="date" stroke="#8a93a4" minTickGap={40} />
          <YAxis stroke="#8a93a4" tickFormatter={(v) => v.toLocaleString()} />
          <Tooltip
            contentStyle={{ background: '#181b22', border: '1px solid #2a2f3a', fontSize: 12 }}
            labelStyle={{ color: '#8a93a4' }}
            formatter={(v: number) => v.toLocaleString() + ' 張'}
          />
          <Legend wrapperStyle={{ fontSize: 12 }} />
          <ReferenceLine y={0} stroke="#8a93a4" />
          <Bar dataKey="外資" stackId="inst" fill="#5aa9ff" />
          <Bar dataKey="投信" stackId="inst" fill="#f0b429" />
          <Bar dataKey="自營" stackId="inst" fill="#8a6cff" />
        </BarChart>
      </ResponsiveContainer>
    </div>
  )
}
