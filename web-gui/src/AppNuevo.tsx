import React, { useEffect, useState } from 'react';
import ForceGraph2D from 'react-force-graph-2d';
import axios from 'axios';
import { Activity, Shield, Ticket, MessageSquare, Database, LogOut, Send, Lock, User as UserIcon } from 'lucide-react';
import { motion } from 'framer-motion';

const API_BASE = 'http://localhost:8000';

interface Node {
  id: string;
  label: string;
  status: 'up' | 'down';
  city: string;
  type: string;
  power: number;
}

interface TicketItem {
  id: string;
  device: string;
  status: string;
  created_at: string;
}

const App = () => {
  const [user, setUser] = useState<any>(null);
  const [loginData, setLoginData] = useState({ username: '', password: '' });
  const [loginError, setLoginError] = useState('');

  const handleLogin = async (e: React.FormEvent) => {
    e.preventDefault();
    try {
      const resp = await axios.post(`${API_BASE}/auth/login`, loginData);
      setUser(resp.data);
    } catch (err) {
      setLoginError('Credenciales incorrectas');
    }
  };

  if (!user) {
    return (
      <div className="min-h-screen bg-[#0d1117] flex items-center justify-center p-4">
        <motion.div 
          initial={{ opacity: 0, y: 20 }}
          animate={{ opacity: 1, y: 0 }}
          className="bg-[#161b22] border border-[#30363d] p-8 rounded-2xl shadow-2xl w-full max-w-md"
        >
          <div className="flex flex-col items-center mb-8">
            <div className="bg-blue-600 p-3 rounded-xl mb-4">
              <Shield size={32} className="text-white" />
            </div>
            <h1 className="text-2xl font-bold text-white">TelcoOps NOC</h1>
            <p className="text-gray-500 text-sm">Ingresa a la plataforma de control</p>
          </div>

          <form onSubmit={handleLogin} className="space-y-4">
            <div>
              <label className="text-xs uppercase tracking-widest text-gray-500 font-bold mb-1 block">Usuario</label>
              <div className="relative">
                <UserIcon className="absolute left-3 top-2.5 text-gray-600" size={18} />
                <input 
                  type="text" 
                  className="w-full bg-[#0d1117] border border-[#30363d] rounded-lg py-2 pl-10 pr-4 text-white focus:border-blue-500 outline-none transition-all"
                  placeholder="admin1"
                  value={loginData.username}
                  onChange={e => setLoginData({...loginData, username: e.target.value})}
                />
              </div>
            </div>
            <div>
              <label className="text-xs uppercase tracking-widest text-gray-500 font-bold mb-1 block">Contraseña</label>
              <div className="relative">
                <Lock className="absolute left-3 top-2.5 text-gray-600" size={18} />
                <input 
                  type="password" 
                  className="w-full bg-[#0d1117] border border-[#30363d] rounded-lg py-2 pl-10 pr-4 text-white focus:border-blue-500 outline-none transition-all"
                  placeholder="••••••••"
                  value={loginData.password}
                  onChange={e => setLoginData({...loginData, password: e.target.value})}
                />
              </div>
            </div>
            {loginError && <p className="text-red-500 text-sm text-center">{loginError}</p>}
            <button className="w-full bg-blue-600 hover:bg-blue-700 text-white font-bold py-3 rounded-lg transition-all shadow-lg shadow-blue-900/20">
              Iniciar Sesión
            </button>
          </form>
        </motion.div>
      </div>
    );
  }

  return <Dashboard user={user} onLogout={() => setUser(null)} />;
};

const Dashboard = ({ user, onLogout }: { user: any, onLogout: () => void }) => {
  const [nodes, setNodes] = useState<Node[]>([]);
  const [links, setLinks] = useState<any[]>([]);
  const [tickets, setTickets] = useState<TicketItem[]>([]);
  const [chatMessages, setChatMessages] = useState<any[]>([
    { role: 'ai', text: `Hola ${user.full_name}, soy el asistente del NOC. ¿En qué puedo ayudarte hoy?` }
  ]);
  const [inputMsg, setInputMsg] = useState('');
  const [isTyping, setIsTyping] = useState(false);
  const [selectedNode, setSelectedNode] = useState<Node | null>(null);

  useEffect(() => {
    const fetchData = async () => {
      try {
        const [topo, tick] = await Promise.all([
            axios.get(`${API_BASE}/inventory/topology`),
            axios.get(`${API_BASE}/tickets`)
        ]);
        setNodes(topo.data.nodes);
        setLinks(topo.data.edges.map((e: any) => ({ source: e.from, target: e.to, type: e.type })));
        setTickets(tick.data);
      } catch (err) { console.error(err); }
    };
    fetchData();

    const interval = setInterval(async () => {
      try {
        const res = await axios.get(`${API_BASE}/monitoring/status`);
        if (res.data.type === 'status_update') {
          setNodes(prev => prev.map(n => ({ ...n, status: res.data.data[n.id] || n.status })));
        }
      } catch (e) { console.error("Polling error", e); }
    }, 3000);

    return () => clearInterval(interval);
  }, []);

  const sendChat = async () => {
    if (!inputMsg.trim()) return;
    const userMsg = inputMsg;
    setChatMessages(prev => [...prev, { role: 'user', text: userMsg }]);
    setInputMsg('');
    setIsTyping(true);
    try {
      const resp = await axios.post(`${API_BASE}/chat`, { message: userMsg, username: user.username });
      setChatMessages(prev => [...prev, { role: 'ai', text: resp.data.response }]);
    } catch {
      setChatMessages(prev => [...prev, { role: 'ai', text: 'Error de IA' }]);
    } finally {
      setIsTyping(false);
    }
  };

  const toggleDevice = async (node: Node) => {
    const newStatus = node.status === 'up' ? 'down' : 'null';
    try {
      await axios.post(`${API_BASE}/devices/${node.id}/override`, { status: newStatus });
      setNodes(prev => prev.map(n => n.id === node.id ? { ...n, status: newStatus === 'null' ? 'up' : 'down' } : n));
      if (selectedNode && selectedNode.id === node.id) {
        setSelectedNode({...node, status: newStatus === 'null' ? 'up' : 'down'});
      }
    } catch { alert("Error al cambiar estado"); }
  };

  return (
    <div className="min-h-screen bg-[#0d1117] text-white p-6">
      <header className="flex items-center justify-between mb-8 pb-4 border-b border-[#30363d]">
        <div className="flex items-center gap-3">
          <Activity size={24} className="text-blue-500" />
          <h1 className="text-xl font-bold">TelcoOps — Fiber NOC</h1>
        </div>
        <button onClick={onLogout} className="text-gray-500 hover:text-white"><LogOut size={20}/></button>
      </header>

      <div className="grid grid-cols-12 gap-6 h-[calc(100vh-160px)]">
        <div className="col-span-3 flex flex-col gap-4">
          <div className="bg-[#161b22] border border-[#30363d] p-4 rounded-lg flex-1 overflow-y-auto">
            <h3 className="text-xs font-bold text-gray-500 uppercase mb-4">Inventario</h3>
            {nodes.map(node => (
              <div key={node.id} className="p-3 bg-[#0d1117] border border-[#30363d] rounded flex justify-between items-center mb-2">
                <div>
                  <p className="text-xs font-bold">{node.label}</p>
                  <p className="text-[10px] text-gray-500">{node.city}</p>
                </div>
                <button onClick={() => toggleDevice(node)} className={`px-2 py-1 rounded text-[9px] font-bold ${node.status === 'up' ? 'bg-red-900 text-red-400' : 'bg-green-900 text-green-400'}`}>
                  {node.status === 'up' ? 'Caída' : 'Restaurar'}
                </button>
              </div>
            ))}
          </div>

          <div className="bg-[#161b22] border border-[#30363d] p-4 rounded-lg">
             <h3 className="text-xs font-bold text-gray-500 uppercase mb-4">Gestión de Backups</h3>
             <button onClick={async () => { await axios.post(`${API_BASE}/backup`); alert("Backup iniciado"); }} className="w-full bg-yellow-600 py-2 rounded text-xs font-bold text-black">
                Ejecutar Backup Diario
             </button>
          </div>
        </div>

        <div className="col-span-6 bg-[#161b22] border border-[#30363d] rounded-lg overflow-hidden relative">
          <ForceGraph2D
            graphData={{ nodes, links }}
            nodeLabel="label"
            nodeColor={(n: any) => n.status === 'up' ? '#00cc66' : '#ff4444'}
            onNodeClick={(n: any) => setSelectedNode(n)}
            backgroundColor="#0d1117"
            cooldownTicks={0}
          />
          {selectedNode && (
            <motion.div initial={{ x: 200 }} animate={{ x: 0 }} className="absolute right-0 top-0 bottom-0 w-64 bg-[#161b22] border-l border-[#30363d] p-6">
              <h3 className="font-bold mb-4">{selectedNode.label}</h3>
              <p className="text-sm text-gray-400">Estado: {selectedNode.status.toUpperCase()}</p>
              <button onClick={() => toggleDevice(selectedNode)} className="w-full mt-6 bg-red-600 py-2 rounded text-xs font-bold">Simular Caída</button>
            </motion.div>
          )}
        </div>

        <div className="col-span-3 bg-[#161b22] border border-[#30363d] rounded-lg p-4 flex flex-col">
            <h3 className="text-xs font-bold mb-4">IA Assistant</h3>
            <div className="flex-1 overflow-y-auto mb-4 space-y-2">
                {chatMessages.map((m, i) => <div key={i} className="text-xs p-2 bg-[#0d1117] rounded">{m.text}</div>)}
            </div>
             <div className="flex gap-2">
              <input value={inputMsg} onChange={e => setInputMsg(e.target.value)} className="flex-1 bg-[#0d1117] border border-[#30363d] rounded p-2 text-xs" />
              <button onClick={sendChat} className="bg-blue-600 p-2 rounded"><Send size={14}/></button>
            </div>
        </div>
      </div>
    </div>
  );
};

export default App;
