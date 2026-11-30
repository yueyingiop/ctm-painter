# Forge 1.20.1 动态连接模型接入

适用 Minecraft 1.20.1、Forge 47.x、Java 17。

## 接入步骤

1. 将导出包的 assets 目录复制到模组的 src/main/resources。
2. 将 forge-integration/src/main/java 目录的内容合并到模组的 src/main/java。
3. 确认源码中的 modid 与导出设置的模组 ID 一致。导出时已经填入所选 ID。
4. 使用该 ID 正常注册方块和 BlockItem，资源路径对应导出设置的方块 ID。
5. 运行模组并放置方块。每个面的纹理由该面所在平面内的同种方块决定。

同一个模组导出多个方块时，共用一份 ConnectedTextureModels.java。
导出会按模组 ID 生成独立 Java 包名，支持多个模组各自接入。
主模型中的 loader 与事件注册在同一模组命名空间。
透明方块的 BlockBehaviour.Properties 可按项目需要设置 noOcclusion，防止相邻方块被不适当遮挡。

## 运行方式

模型加载器读取 256 项邻域查找表，预烘焙每个独立 cube_all 模型。
区块重建时，getModelData 为六个面各计算一个八位连接码。
getQuads 按当前面选择对应纹理。此实现可用于普通方块。
主模型通过 groups 与 face_groups 记录纹理组和六个面的分配。
每个面的连接码在其所分配的纹理组内选择模型，共享组的多个面分别计算各自邻域。
物品与缺少邻域数据的预览使用由六个面各自的无连接纹理组成的模型。
加载器同时支持早期单纹理组的 variants 格式。替换现有模组中的加载器源码后，可同时使用新旧导出模型。

纹理局部上、右方向与 Minecraft cube_all 的默认 UV 对齐。
竖直面的 N 指向世界上方，水平顶面的 N 指向世界北方，底面的 N 指向世界南方。
连接条件为相同的 Block 类型，方块状态属性可有差异。
跨不同 Block 类型连接的规则可在 getModelData 的 is(state.getBlock()) 判断处扩展。

## 三维连接阻挡

主模型的 `spatial_blocking` 按纹理组 ID 保存开关。加载器为六个面分别读取所属组的设置。
开启后沿当前面的朝外法线检查每个邻块外侧一格，同种方块覆盖对应面时取消该邻块的连接。
被遮住的一级邻块还会中断与该边相邻的两个角位。不同 Block 类型沿用独立连接规则。
需要将新版源码与导出模型一起接入目标模组。旧版模型缺省关闭此选项。

## 静态模型使用

每个独立连接图都有一个标准 cube_all JSON。
可在自己的 blockstate JSON 中直接引用这些独立模型。
方块模型与贴图按方块 ID 分目录。以 `examplemod:my_block` 为例，主模型的资源 ID 是
`examplemod:block/my_block/my_block`，对应 `assets/examplemod/models/block/my_block/my_block.json`。
如有手写模型引用，请按新目录更新资源 ID。
动态主模型的 loader 注册由随包源码提供。

## 验证范围

开发时会对导出的源码进行 Forge 1.20.1 类路径编译核对。
实际游戏中的光照、透明排序以及与其他渲染模组的兼容性仍需要在目标整合包中验证。
