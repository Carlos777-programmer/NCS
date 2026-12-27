import json
from datetime import datetime, date, timedelta
from django.http import JsonResponse
from django.contrib.auth.views import LoginView
from django.contrib.auth.mixins import LoginRequiredMixin, UserPassesTestMixin
from django.shortcuts import render, redirect, get_object_or_404
from django.contrib.auth.decorators import login_required
from django.urls import reverse_lazy
from django.utils import timezone
from django.db.models import Sum, Q, OuterRef, Subquery
from django.views.generic import ListView, CreateView, UpdateView, DeleteView
from django.core.serializers.json import DjangoJSONEncoder
from .models import Cliente, Veiculo, OrdemServico, Servico, Agendamento, Gasto, FolhaPagamento
from .forms import ClienteForm, VeiculoForm, LoginForm, OrdemServicoForm, ServicoForm, AgendamentoForm, GastoForm, FolhaPagamentoForm

TIPOS_FILTRO_VALIDOS = ('dia', 'mes', 'trimestre', 'semanal', 'ano', 'tudo')


def _resolver_parametros_filtro(request):
    hoje_local = timezone.localdate()
    hoje_iso = timezone.localtime(timezone.now())

    tipo_filtro = request.GET.get('tipo', 'mes').strip()
    if tipo_filtro not in TIPOS_FILTRO_VALIDOS:
        tipo_filtro = 'tudo'

    dia_param = request.GET.get('dia', hoje_local.strftime('%Y-%m-%d')).strip()
    mes_param = request.GET.get('mes', str(hoje_local.month).zfill(2)).strip()
    trimestre_param = request.GET.get('trimestre', '1').strip()
    semana_param = request.GET.get('semana', str(hoje_iso.isocalendar()[1])).strip()
    ano_param = request.GET.get('ano', str(hoje_local.year)).strip()

    try:
        ano = int(ano_param)
    except ValueError:
        ano = hoje_local.year

    try:
        data_dia = date.fromisoformat(dia_param)
    except ValueError:
        data_dia = hoje_local
        dia_param = data_dia.strftime('%Y-%m-%d')

    try:
        mes = int(mes_param)
        if not 1 <= mes <= 12:
            mes = hoje_local.month
    except ValueError:
        mes = hoje_local.month

    try:
        trimestre = int(trimestre_param)
        if trimestre not in (1, 2, 3, 4):
            trimestre = 1
    except ValueError:
        trimestre = 1

    try:
        semana = int(semana_param)
        if not 1 <= semana <= 53:
            semana = hoje_iso.isocalendar()[1]
    except ValueError:
        semana = hoje_iso.isocalendar()[1]

    return {
        'tipo_filtro': tipo_filtro,
        'dia_param': dia_param,
        'data_dia': data_dia,
        'mes_param': str(mes).zfill(2),
        'mes': mes,
        'trimestre_param': str(trimestre),
        'trimestre': trimestre,
        'semana_param': str(semana),
        'semana': semana,
        'ano': ano,
        'ano_param': str(ano),
        'hoje_local': hoje_local,
        'hoje_iso': hoje_iso,
    }


def _filtrar_por_periodo(qs, campo_data, params, is_datetime=False):
    tipo = params['tipo_filtro']
    ano = params['ano']

    if tipo == 'dia':
        dia = params['data_dia']
        if is_datetime:
            tz = timezone.get_current_timezone()
            inicio = timezone.make_aware(datetime.combine(dia, datetime.min.time()), tz)
            fim = inicio + timedelta(days=1)
            return qs.filter(**{f'{campo_data}__gte': inicio, f'{campo_data}__lt': fim})
        return qs.filter(**{campo_data: dia})

    if tipo == 'mes':
        return qs.filter(**{f'{campo_data}__year': ano, f'{campo_data}__month': params['mes']})

    if tipo == 'trimestre':
        meses_map = {1: [1, 2, 3], 2: [4, 5, 6], 3: [7, 8, 9], 4: [10, 11, 12]}
        meses = meses_map.get(params['trimestre'], [1, 2, 3])
        return qs.filter(**{f'{campo_data}__year': ano, f'{campo_data}__month__in': meses})

    if tipo == 'semanal':
        return qs.filter(**{f'{campo_data}__year': ano, f'{campo_data}__week': params['semana']})

    if tipo == 'ano':
        return qs.filter(**{f'{campo_data}__year': ano})

    return qs


def login_view(request):
    return render(request, 'core/login.html')


class CustomLoginView(LoginView):
    template_name = 'core/login.html'
    authentication_form = LoginForm
    redirect_authenticated_user = True


@login_required
def dashboard(request):
    params = _resolver_parametros_filtro(request)
    tipo_filtro = params['tipo_filtro']
    ano = params['ano']

    # 1. Querysets base para aplicação dos filtros avançados
    ordens_query = _filtrar_por_periodo(
        OrdemServico.objects.all().order_by('-criado_em'), 'criado_em', params, is_datetime=True
    )
    gastos_query = _filtrar_por_periodo(Gasto.objects.all(), 'data', params, is_datetime=False)
    folha_query = _filtrar_por_periodo(FolhaPagamento.objects.all(), 'data', params, is_datetime=False)

    # 2. Cálculos financeiros baseados no período filtrado ativo
    faturamento_periodo = ordens_query.filter(status='CONCLUIDO').aggregate(total=Sum('valor_total'))['total'] or 0
    gastos_periodo = gastos_query.aggregate(total=Sum('valor'))['total'] or 0
    folha_periodo = folha_query.aggregate(total=Sum('valor'))['total'] or 0

    # Lucro Líquido = Faturamento - Gastos - Folha de Pagamento/Retiradas
    lucro_periodo = faturamento_periodo - gastos_periodo - folha_periodo

    # 2.1 Séries para gráficos (Barras + Onda)
    meses_labels = ['Jan', 'Fev', 'Mar', 'Abr', 'Mai', 'Jun', 'Jul', 'Ago', 'Set', 'Out', 'Nov', 'Dez']
    serie_faturamento = []
    serie_gastos = []
    serie_folha = []
    serie_lucro = []

    if tipo_filtro in ('dia', 'mes', 'trimestre', 'ano', 'tudo'):
        grafico_labels = meses_labels
        for m in range(1, 13):
            base_os = OrdemServico.objects.filter(status='CONCLUIDO', criado_em__month=m)
            base_gasto = Gasto.objects.filter(data__month=m)
            base_folha = FolhaPagamento.objects.filter(data__month=m)

            if tipo_filtro != 'tudo':
                base_os = base_os.filter(criado_em__year=ano)
                base_gasto = base_gasto.filter(data__year=ano)
                base_folha = base_folha.filter(data__year=ano)

            fat_m = float(base_os.aggregate(total=Sum('valor_total'))['total'] or 0)
            gas_m = float(base_gasto.aggregate(total=Sum('valor'))['total'] or 0)
            fol_m = float(base_folha.aggregate(total=Sum('valor'))['total'] or 0)

            serie_faturamento.append(fat_m)
            serie_gastos.append(gas_m)
            serie_folha.append(fol_m)
            serie_lucro.append(fat_m - gas_m - fol_m)
    else:
        # Semanal: mostra os dias da semana selecionada (Seg a Dom)
        grafico_labels = ['Seg', 'Ter', 'Qua', 'Qui', 'Sex', 'Sáb', 'Dom']
        os_semana = ordens_query.filter(status='CONCLUIDO')
        for dia_iso in range(1, 8):
            fat_d = sum(float(o.valor_total or 0) for o in os_semana if timezone.localtime(o.criado_em).isoweekday() == dia_iso)
            gas_d = sum(float(g.valor or 0) for g in gastos_query if g.data.isoweekday() == dia_iso)
            fol_d = sum(float(f.valor or 0) for f in folha_query if f.data.isoweekday() == dia_iso)

            serie_faturamento.append(fat_d)
            serie_gastos.append(gas_d)
            serie_folha.append(fol_d)
            serie_lucro.append(fat_d - gas_d - fol_d)

    # 2.2 Composição de saídas (Rosca / Pizza)
    gastos_por_cat = (
        gastos_query.values('categoria')
        .annotate(total=Sum('valor'))
        .order_by('-total')
    )
    pizza_labels = []
    pizza_valores = []
    for item in gastos_por_cat:
        if item['total']:
            pizza_labels.append(item['categoria'] or 'Sem categoria')
            pizza_valores.append(float(item['total']))

    if float(folha_periodo or 0) > 0:
        pizza_labels.append('Folha / Retiradas')
        pizza_valores.append(float(folha_periodo))

    # 3. Ordens de Serviço filtradas para a tabela do Dashboard
    recentes_os = ordens_query[:10]

    context = {
        'faturamento_periodo': faturamento_periodo,
        'gastos_periodo': gastos_periodo,
        'folha_periodo': folha_periodo,
        'lucro_periodo': lucro_periodo,
        'recentes_os': recentes_os,
        'tipo_filtro': tipo_filtro,
        'dia_atual': params['dia_param'],
        'mes_atual': params['mes_param'],
        'trimestre_atual': params['trimestre_param'],
        'semana_atual': params['semana_param'],
        'ano_atual': params['ano_param'],
        'grafico_labels_json': json.dumps(grafico_labels, cls=DjangoJSONEncoder),
        'serie_faturamento_json': json.dumps(serie_faturamento, cls=DjangoJSONEncoder),
        'serie_gastos_json': json.dumps(serie_gastos, cls=DjangoJSONEncoder),
        'serie_folha_json': json.dumps(serie_folha, cls=DjangoJSONEncoder),
        'serie_lucro_json': json.dumps(serie_lucro, cls=DjangoJSONEncoder),
        'pizza_labels_json': json.dumps(pizza_labels, cls=DjangoJSONEncoder),
        'pizza_valores_json': json.dumps(pizza_valores, cls=DjangoJSONEncoder),
    }
    return render(request, 'core/dashboard.html', context)


@login_required
def clientes_list(request):
    hoje = timezone.localdate()
    query = request.GET.get('q', '').strip()
    filtro_visita = request.GET.get('visita', 'todos').strip()

    ultima_os_subquery = (
        OrdemServico.objects.filter(cliente=OuterRef('pk'))
        .order_by('-criado_em')
        .values('criado_em')[:1]
    )

    clientes_qs = (
        Cliente.objects.annotate(ultima_os_data=Subquery(ultima_os_subquery))
        .order_by('-criado_em')
    )

    if query:
        clientes_qs = clientes_qs.filter(
            Q(nome__icontains=query) |
            Q(telefone__icontains=query)
        )

    clientes = []
    for cliente in clientes_qs:
        dias_ultima_visita = None
        if cliente.ultima_os_data:
            data_ref = (
                timezone.localtime(cliente.ultima_os_data).date()
                if hasattr(cliente.ultima_os_data, 'tzinfo') and cliente.ultima_os_data.tzinfo
                else (cliente.ultima_os_data.date() if hasattr(cliente.ultima_os_data, 'date') else cliente.ultima_os_data)
            )
            dias_ultima_visita = max((hoje - data_ref).days, 0)

        cliente.dias_ultima_visita = dias_ultima_visita

        if filtro_visita == 'ate_15':
            if dias_ultima_visita is not None and dias_ultima_visita <= 15:
                clientes.append(cliente)
        elif filtro_visita == '16_30':
            if dias_ultima_visita is not None and 16 <= dias_ultima_visita <= 30:
                clientes.append(cliente)
        elif filtro_visita == 'acima_30':
            if dias_ultima_visita is not None and dias_ultima_visita > 30:
                clientes.append(cliente)
        elif filtro_visita == 'sem_visita':
            if dias_ultima_visita is None:
                clientes.append(cliente)
        else:
            clientes.append(cliente)

    context = {
        'clientes': clientes,
        'query': query,
        'filtro_visita': filtro_visita,
    }
    return render(request, 'core/clientes_list.html', context)


@login_required
def cliente_create(request):
    if request.method == 'POST':
        form = ClienteForm(request.POST)
        if form.is_valid():
            form.save()
            return redirect('clientes_list')
    else:
        form = ClienteForm()
    return render(request, 'core/cliente_form.html', {'form': form})


@login_required
def cliente_update(request, pk):
    cliente = get_object_or_404(Cliente, pk=pk)
    if request.method == 'POST':
        form = ClienteForm(request.POST, instance=cliente)
        if form.is_valid():
            form.save()
            return redirect('clientes_list')
    else:
        form = ClienteForm(instance=cliente)
    return render(request, 'core/cliente_form.html', {'form': form, 'editando': True})


@login_required
def cliente_delete(request, pk):
    cliente = get_object_or_404(Cliente, pk=pk)
    cliente.delete()
    return redirect('clientes_list')


@login_required
def veiculos_list(request):
    query = request.GET.get('q', '').strip()
    veiculos = Veiculo.objects.all().select_related('cliente').order_by('-id')

    if query:
        veiculos = veiculos.filter(
            Q(cliente__nome__icontains=query) |
            Q(marca__icontains=query) |
            Q(modelo__icontains=query) |
            Q(placa__icontains=query) |
            Q(ano__icontains=query)
        )

    return render(request, 'core/veiculos_list.html', {'veiculos': veiculos})


@login_required
def veiculo_create(request):
    if request.method == 'POST':
        form = VeiculoForm(request.POST)
        if form.is_valid():
            form.save()
            return redirect('veiculos_list')
    else:
        form = VeiculoForm()
    return render(request, 'core/veiculo_form.html', {'form': form})


@login_required
def veiculo_update(request, pk):
    veiculo = get_object_or_404(Veiculo, pk=pk)
    if request.method == 'POST':
        form = VeiculoForm(request.POST, instance=veiculo)
        if form.is_valid():
            form.save()
            return redirect('veiculos_list')
    else:
        form = VeiculoForm(instance=veiculo)
    return render(request, 'core/veiculo_form.html', {'form': form, 'editando': True})


@login_required
def veiculo_delete(request, pk):
    veiculo = get_object_or_404(Veiculo, pk=pk)
    if request.method == 'POST':
        veiculo.delete()
        return redirect('veiculos_list')
    return render(request, 'core/veiculo_confirm_delete.html', {'veiculo': veiculo})


@login_required
def load_veiculos(request):
    cliente_id = request.GET.get('cliente_id')
    veiculos = Veiculo.objects.filter(cliente_id=cliente_id).values('id', 'marca', 'modelo', 'placa')
    return JsonResponse(list(veiculos), safe=False)


@login_required
def ordens_servico_list(request):
    ordens = OrdemServico.objects.all().order_by('-criado_em')

    query = request.GET.get('q', '').strip()
    status_filtro = request.GET.get('status', '').strip()
    params = _resolver_parametros_filtro(request)
    tipo_filtro = params['tipo_filtro']

    if query:
        if query.startswith('#'):
            id_str = query.replace('#', '')
            if id_str.isdigit():
                ordens = ordens.filter(id=id_str)
            else:
                ordens = ordens.none()
        else:
            ordens = ordens.filter(
                Q(cliente__nome__icontains=query) |
                Q(veiculo__marca__icontains=query) |
                Q(veiculo__modelo__icontains=query) |
                Q(veiculo__placa__icontains=query) |
                Q(id__icontains=query)
            )

    if status_filtro:
        ordens = ordens.filter(status=status_filtro)

    ordens = _filtrar_por_periodo(ordens, 'criado_em', params, is_datetime=True)

    context = {
        'ordens': ordens,
        'tipo_filtro': tipo_filtro,
        'status_filtro': status_filtro,
        'dia_atual': params['dia_param'],
        'ano_atual': params['ano_param'],
        'mes_atual': params['mes_param'],
        'trimestre_atual': params['trimestre_param'],
        'semana_atual': params['semana_param'],
    }
    return render(request, 'core/ordens_servico_list.html', context)


@login_required
def ordem_servico_create(request):
    if request.method == 'POST':
        form = OrdemServicoForm(request.POST)
        if form.is_valid():
            form.save()
            return redirect('ordens_servico_list')
    else:
        form = OrdemServicoForm()
    servicos_precos = list(Servico.objects.values('id', 'preco'))
    servicos_json = json.dumps(servicos_precos, cls=DjangoJSONEncoder)

    return render(
        request,
        'core/ordem_servico_form.html',
        {'form': form, 'servicos_json': servicos_json},
    )


class ServicoListView(LoginRequiredMixin, ListView):
    model = Servico
    template_name = 'core/servico_list.html'


class ServicoCreateView(LoginRequiredMixin, CreateView):
    model = Servico
    form_class = ServicoForm
    template_name = 'core/servico_form.html'
    success_url = reverse_lazy('servicos_list')


class ServicoUpdateView(LoginRequiredMixin, UpdateView):
    model = Servico
    form_class = ServicoForm
    template_name = 'core/servico_form.html'
    success_url = reverse_lazy('servicos_list')


class ServicoDeleteView(LoginRequiredMixin, DeleteView):
    model = Servico
    template_name = 'core/servico_confirm_delete.html'
    success_url = reverse_lazy('servicos_list')


class OrdemServicoUpdateView(LoginRequiredMixin, UpdateView):
    model = OrdemServico
    form_class = OrdemServicoForm
    template_name = 'core/ordem_servico_form.html'
    success_url = reverse_lazy('ordens_servico_list')

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        servicos_precos = list(Servico.objects.values('id', 'preco'))
        context['servicos_json'] = json.dumps(
            servicos_precos, cls=DjangoJSONEncoder
        )
        return context


class OrdemServicoDeleteView(LoginRequiredMixin, UserPassesTestMixin, DeleteView):
    model = OrdemServico
    template_name = 'core/ordem_servico_confirm_delete.html'
    success_url = reverse_lazy('ordens_servico_list')

    def test_func(self):
        return self.request.user.is_staff


@login_required
def agendamentos_list(request):
    agora = timezone.now()
    agendamentos = Agendamento.objects.filter(data_hora__gte=agora).order_by('data_hora')
    return render(request, 'core/agendamento_list.html', {'agendamentos': agendamentos})


@login_required
def agendamento_create(request):
    if request.method == 'POST':
        form = AgendamentoForm(request.POST)
        if form.is_valid():
            form.save()
            return redirect('agendamentos_list')
    else:
        form = AgendamentoForm()
    return render(request, 'core/agendamento_form.html', {'form': form})


@login_required
def agendamento_update(request, pk):
    agendamento = get_object_or_404(Agendamento, pk=pk)
    if request.method == 'POST':
        form = AgendamentoForm(request.POST, instance=agendamento)
        if form.is_valid():
            form.save()
            return redirect('agendamentos_list')
    else:
        form = AgendamentoForm(instance=agendamento)
    return render(request, 'core/agendamento_form.html', {'form': form, 'editando': True})


@login_required
def agendamento_delete(request, pk):
    agendamento = get_object_or_404(Agendamento, pk=pk)
    if request.method == 'POST':
        agendamento.delete()
        return redirect('agendamentos_list')
    return render(request, 'core/agendamento_confirm_delete.html', {'agendamento': agendamentos})


@login_required
def gastos_list(request):
    params = _resolver_parametros_filtro(request)
    tipo_filtro = params['tipo_filtro']
    ano = params['ano']

    gastos = _filtrar_por_periodo(Gasto.objects.all().order_by('-data'), 'data', params, is_datetime=False)

    total_filtrado = gastos.aggregate(total=Sum('valor'))['total'] or 0
    total_ano = Gasto.objects.filter(data__year=ano).aggregate(total=Sum('valor'))['total'] or 0

    context = {
        'gastos': gastos,
        'total_filtrado': total_filtrado,
        'total_ano': total_ano,
        'tipo_filtro': tipo_filtro,
        'dia_atual': params['dia_param'],
        'mes_atual': params['mes_param'],
        'trimestre_atual': params['trimestre_param'],
        'semana_atual': params['semana_param'],
        'ano_atual': params['ano_param'],
    }
    return render(request, 'core/gastos_list.html', context)


@login_required
def gasto_create(request):
    if request.method == 'POST':
        form = GastoForm(request.POST)
        if form.is_valid():
            form.save()
            return redirect('gastos_list')
    else:
        form = GastoForm()
    return render(request, 'core/gasto_form.html', {'form': form})


@login_required
def gasto_update(request, pk):
    gasto = get_object_or_404(Gasto, pk=pk)
    if request.method == 'POST':
        form = GastoForm(request.POST, instance=gasto)
        if form.is_valid():
            form.save()
            return redirect('gastos_list')
    else:
        form = GastoForm(instance=gasto)
    return render(request, 'core/gasto_form.html', {'form': form})


@login_required
def gasto_delete(request, pk):
    gasto = get_object_or_404(Gasto, pk=pk)
    if request.method == 'POST':
        gasto.delete()
        return redirect('gastos_list')
    return render(request, 'core/gasto_confirm_delete.html', {'gasto': gasto})


@login_required
def folha_pagamento_list(request):
    params = _resolver_parametros_filtro(request)
    tipo_filtro = params['tipo_filtro']
    ano = params['ano']

    pagamentos = _filtrar_por_periodo(
        FolhaPagamento.objects.all(), 'data', params, is_datetime=False
    ).order_by('-data')

    total_filtrado = pagamentos.aggregate(total=Sum('valor'))['total'] or 0
    total_ano = FolhaPagamento.objects.filter(data__year=ano).aggregate(total=Sum('valor'))['total'] or 0

    if request.method == 'POST':
        form = FolhaPagamentoForm(request.POST)
        if form.is_valid():
            form.save()
            return redirect('folha_pagamento_list')
    else:
        form = FolhaPagamentoForm()

    context = {
        'pagamentos': pagamentos,
        'form': form,
        'total_filtrado': total_filtrado,
        'total_ano': total_ano,
        'tipo_filtro': tipo_filtro,
        'dia_atual': params['dia_param'],
        'mes_atual': params['mes_param'],
        'trimestre_atual': params['trimestre_param'],
        'semana_atual': params['semana_param'],
        'ano_atual': params['ano_param'],
    }
    return render(request, 'core/folha_pagamento_list.html', context)
