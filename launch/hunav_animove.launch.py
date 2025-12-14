import os
from ament_index_python.packages import get_package_share_directory
from launch import LaunchDescription
from launch.actions import (IncludeLaunchDescription, DeclareLaunchArgument,
                            TimerAction, SetEnvironmentVariable, RegisterEventHandler, LogInfo)
from launch.event_handlers import OnProcessExit
from launch.launch_description_sources import PythonLaunchDescriptionSource
from launch.substitutions import LaunchConfiguration
from launch_ros.actions import Node

def generate_launch_description():
    # === 1. パスとファイルの取得 ===
    hunav_gazebo_pkg = get_package_share_directory('hunav_gazebo_wrapper')
    animove_pkg = get_package_share_directory('animove')
    pkg_gazebo_ros = get_package_share_directory('gazebo_ros')

    # 設定ファイルパス
    # hunav_loaderのみが設定ファイルを読み込む
    # hunav_agent_managerは hunav_loaderから情報を取得する
    agents_loader_file = os.path.join(hunav_gazebo_pkg, 'scenarios', 'agents_test.yaml')
    map_file = os.path.join(hunav_gazebo_pkg, 'maps', 'sim_map.yaml')
    base_world_file = os.path.join(hunav_gazebo_pkg, 'worlds', 'test.world')
    # 生成されるワールドの出力先
    generated_world_path = os.path.join(hunav_gazebo_pkg, 'worlds', 'generatedWorld.world')

    # === 2. 環境変数の設定 (モデルパスなど) ===
    install_dir = get_package_share_directory('hunav_gazebo_wrapper')
    hunav_models = os.path.join(install_dir, 'models')

    gazebo_model_path = os.environ.get('GAZEBO_MODEL_PATH', '')
    gazebo_plugin_path = os.environ.get('GAZEBO_PLUGIN_PATH', '')
    gazebo_resource_path = os.environ.get('GAZEBO_RESOURCE_PATH', '')

    os.environ['GAZEBO_MODEL_PATH'] = f"{hunav_models}:{gazebo_model_path}"
    os.environ['GAZEBO_PLUGIN_PATH'] = f"/usr/lib/x86_64-linux-gnu/gazebo-11/plugins:{gazebo_plugin_path}"
    os.environ['GAZEBO_RESOURCE_PATH'] = f"{hunav_models}:/usr/share/gazebo-11:{gazebo_resource_path}"

    # === 3. ノード定義 ===

    # A. HuNav Loader (WorldGeneratorがこのノードからパラメータを読み取る)
    hunav_loader = Node(
        package='hunav_agent_manager',
        executable='hunav_loader',
        name='hunav_loader',
        output='screen',
        parameters=[
            agents_loader_file,
            {'use_sim_time': True}
        ]
    )

    # B. HuNav Agent Manager (最重要: これが動かないと人は出ません)
    # hunav_loaderから情報を取得するため、設定ファイルは不要
    hunav_manager = Node(
        package='hunav_agent_manager',
        executable='hunav_agent_manager',
        name='hunav_agent_manager',
        output='screen',
        parameters=[
            {'use_sim_time': True}
        ]
    )

    # C. World Generator (Managerが起動した後に実行)
    # サービスが利用可能になるまでリトライするロジックは内部に含まれていますが、
    # Manager起動の時間を稼ぐためにTimerに入れます。
    hunav_gazebo_worldgen_node = Node(
        package='hunav_gazebo_wrapper',
        executable='hunav_gazebo_world_generator',
        name='hunav_gazebo_world_generator',
        output='screen',
        parameters=[
            {'base_world': base_world_file},
            {'use_gazebo_obs': True},
            {'update_rate': 100.0},
            {'robot_name': 'animove'},
            {'global_frame_to_publish': 'map'},
            {'use_navgoal_to_start': False},
            {'navgoal_topic': 'goal_pose'},
            {'ignore_models': 'ground_plane'},
            {'use_sim_time': True}
        ]
    )

    # D. Gazeboの起動 (ワールド生成が終わった頃を見計らって起動)
    gazebo_launch = IncludeLaunchDescription(
        PythonLaunchDescriptionSource(
            os.path.join(pkg_gazebo_ros, 'launch', 'gazebo.launch.py')
        ),
        launch_arguments={
            'world': generated_world_path, # ここで生成されたワールドを指定
            'verbose': 'true',
            'gui': 'true',
        }.items()
    )

    # E. ロボットのSpawn (Gazebo起動後)
    # コントローラ起動のタイムアウトを延長するための引数は spawn_animove 内部にあるはずですが、
    # ここではLaunchファイルを呼び出すだけです。
    spawn_animove = IncludeLaunchDescription(
        PythonLaunchDescriptionSource([
            os.path.join(animove_pkg, 'launch', 'spawn_animove.launch.py')
        ])
    )

    # F. Nav2 Navigation (ナビゲーションスタック)
    nav2_params_file = os.path.join(animove_pkg, 'config', 'nav2_params.yaml')
    navigation_launch = IncludeLaunchDescription(
        PythonLaunchDescriptionSource([
            os.path.join(animove_pkg, 'launch', 'navigation_launch.py')
        ]),
        launch_arguments={
            'use_sim_time': 'true',
            'params_file': nav2_params_file,
            'autostart': 'true'
        }.items()
    )

    # G. AMCL Localization (自己位置推定)
    amcl_launch = IncludeLaunchDescription(
        PythonLaunchDescriptionSource([
            os.path.join(get_package_share_directory('nav2_bringup'),
                        'launch', 'localization_launch.py')
        ]),
        launch_arguments={
            'use_sim_time': 'true',
            'map': map_file,
            'params_file': nav2_params_file
        }.items()
    )

    # H. RViz2 (可視化)
    rviz_config_file = os.path.join(
        get_package_share_directory('nav2_bringup'),
        'rviz', 'nav2_default_view.rviz'
    )
    rviz_node = Node(
        package='rviz2',
        executable='rviz2',
        name='rviz2',
        arguments=['-d', rviz_config_file],
        parameters=[{'use_sim_time': True}],
        output='screen'
    )

    # === 4. 起動シーケンスの制御 ===

    # Step 1: インフラとManagerを起動
    # Managerが死ぬと他が動かないため、まずはこれを確実に立ち上げます。
    start_infrastructure = [
        hunav_loader,
        hunav_manager
    ]

    # Step 2: ワールド生成 (Manager起動から3秒後)
    # これが成功しないと "generatedWorld.world" が更新されません。
    delayed_world_gen = TimerAction(
        period=3.0,
        actions=[hunav_gazebo_worldgen_node]
    )

    # Step 3: Gazebo起動 (ワールド生成開始から更に4秒後)
    # ファイル書き込み時間を考慮して十分待ちます。
    delayed_gazebo = TimerAction(
        period=7.0,
        actions=[gazebo_launch]
    )

    # Step 4: ロボットSpawn (Gazebo起動から3秒後)
    # GazeboのClockが安定してからロボットを入れることでコントローラエラーを防ぎます。
    delayed_spawn = TimerAction(
        period=10.0,
        actions=[spawn_animove]
    )

    # Step 5: Nav2起動 (ロボットSpawnから3秒後)
    # ロボットが完全にスポーンしてからナビゲーションを起動します。
    delayed_nav2 = TimerAction(
        period=13.0,
        actions=[navigation_launch]
    )

    # Step 6: AMCL起動 (Nav2と同時)
    delayed_amcl = TimerAction(
        period=13.0,
        actions=[amcl_launch]
    )

    # Step 7: Rviz起動 (Nav2起動から2秒後)
    delayed_rviz = TimerAction(
        period=15.0,
        actions=[rviz_node]
    )

    return LaunchDescription(
        start_infrastructure +
        [delayed_world_gen, delayed_gazebo, delayed_spawn, delayed_nav2, delayed_amcl, delayed_rviz]
    )