# Central de Grade Esportiva — IBOPE Repucom (`GradeEsportiva`)

Sistema web corporativo 100% Python (FastAPI + SQLite WAL + APScheduler + Playwright + OpenPyXL + `ldap3`) para coleta automatizada, normalização canônica, auditoria visual e exportação Excel de eventos esportivos transmitidos em fontes oficiais.

Projetado na mesma filosofia arquitetural do **Monitor_Servicos** para operar **24x7 como Serviço Windows** na rede interna — coexistindo na mesma máquina sem qualquer conflito (`Monitor_Servicos` na porta `8092`, **`GradeEsportiva` na porta `8095`**).

## Principais Recursos
- **Login Corporativo Active Directory (AD / LDAP)**: integração `ldap3` com `grupoibope.corp` (`10.1.0.1`), normalização UPN/DOMÍNIO, auto-provisionamento, RBAC (`admin`, `operador`, `visualizador`) e conta local de contingência (`suportesmme` / `CSp@ss2020`).
- **Dashboard Dark NOC com 4 Abas**:
  1. **Grade & Visão Geral**: KPIs, gráficos interativos sem dependência externa (Top Emissoras, Modalidades, Pico por Horário, Volume Diário), filtros combinados e tabela com as **6 colunas canônicas** (`DATA`, `EMISSORA`, `HORA`, `TIME CASA`, `TIME VISITANTE`, `CAMPEONATO`).
  2. **Fontes Oficiais & Site Learner Studio**: conectores oficiais nativos (**YouTube Data API v3**, **CBF/DCO**, **EPG Globo/SporTV/Premiere** e **EPG ESPN/Disney+**) + **Motor Inteligente de Aprendizado de Novos Sites** (intercepta APIs XHR/JSON, JSON-LD, tabelas/cards dinâmicos e opcionalmente Gemini AI com prévia ao vivo e refinamento interativo).
  3. **Central de Logs & Histórico de Coletas**: console em tempo real com filtros por severidade/módulo/busca, histórico completo de jobs e download de `.log`.
  4. **Configurações**: toggle **Modo Headless (já habilitado por padrão)** com opção de abrir o navegador visível, agendamento diário às **09:00 BRT**, planilha mestre `Pasta1.xlsx`, chaves YouTube e Gemini, Dicionário de Prefixos (`FUT`..`TMS`), Aliases de Emissoras e gestão de AD/Usuários.
- **Exportação Excel Canônica (`openpyxl`)**: download de novo `.xlsx` filtrado ou **Append seguro em `Pasta1.xlsx`** (preservando cabeçalhos, estilos, backup automático e zero duplicações).

## Instalação 24x7 no Windows (1-Click)
1. Execute como Administrador: **`1_instalar_dependencias.bat`** (instala bibliotecas Python e Chromium do Playwright).
2. Execute como Administrador: **`2_liberar_firewall_windows.bat`** (libera a porta TCP **`8095`** na rede interna).
3. Execute como Administrador: **`3_instalar_servico.bat`** (registra `GradeEsportiva_Dashboard` + `GradeEsportiva_Watchdog` e sobe imediatamente em segundo plano).

Acesse em:
- Local: `http://localhost:8095`
- Rede interna: `http://<IP_DO_SERVIDOR>:8095`

## Scripts Operacionais
- `status_servico.bat` — verifica PID, porta `8095` e saúde `/api/health`.
- `iniciar_servico.bat` / `parar_servico.bat` / `reiniciar_servico.bat` — controle seguro do serviço.
- `desinstalar_servico.bat` — remove as tarefas agendadas do Windows.
- `backup_github.bat` — sincroniza alterações com o repositório Git.

## Testes Automatizados
```bash
pytest -v
```
